/**
 * form_filler.js — Self-contained assisted-draft form filler for Nexus Browser Bridge.
 *
 * Loaded into the MV3 service worker via `importScripts("form_filler.js")` in `background.js`
 * (and `require("./form_filler.js")` in Node.js DOM tests). Injected via `chrome.scripting.executeScript`,
 * so `fillFormFieldsInFrame` MUST remain 100% self-contained with zero outer closure references.
 */

/**
 * Self-contained draft form-filler injected into target tabs via `chrome.scripting.executeScript`.
 *
 * IMPORTANT: Because Chrome serializes this function to run inside the target tab's isolated world,
 * it MUST NOT reference any outer closures or global variables from `background.js`.
 * Hard-blocks password, file, hidden, submit/button, disabled/readonly, and payment/SSN inputs.
 * Never submits forms.
 *
 * @param {Object<string, any>} fieldsMap - Map of `data-nexus-ref` IDs to draft values
 * @param {Object} [options] - Optional execution flags (`{ submit_search: boolean, defer_search_enter: boolean, files: Object }`).
 *   When `submit_search` is true, dispatches synthetic `Enter` ONLY on idempotent client-side
 *   search/filter inputs (`type="search"`, `role="searchbox"`, or search/filter placeholder/label)
 *   that are NOT owned by a `POST` or un-methoded `<form>` and carry no mutating handler markers.
 *   When `files` is provided (`{ refId: { filename, mime_type, data_base64, size_bytes } }`),
 *   decodes allowlisted bytes into a `File` + `DataTransfer` object for `<input type="file">` (or dropzone).
 */
function fillFormFieldsInFrame(fieldsMap, options = {}) {
  const outcomes = {};
  const filesMap =
    options && options.files && typeof options.files === "object" && !Array.isArray(options.files)
      ? options.files
      : null;
  const hasFields = Boolean(fieldsMap && typeof fieldsMap === "object" && Object.keys(fieldsMap).length > 0);
  const hasFiles = Boolean(filesMap && Object.keys(filesMap).length > 0);
  if (!hasFields && !hasFiles) {
    return outcomes;
  }
  const safeFieldsMap = hasFields ? fieldsMap : {};
  const shouldTriggerSearch = Boolean(options && options.submit_search);
  const deferSearchEnter = Boolean(options && options.defer_search_enter);
  // Snapshot URL once at batch entry so query-param updates triggered by field 1's input listener
  // never falsely mark field 2 as stale inside the same `fill_browser_form` call.
  const liveUrlAtEntry =
    typeof window !== "undefined" && window && window.location && window.location.href
      ? String(window.location.href)
      : "";
  let isSubframe = false;
  try {
    isSubframe = window.self !== window.top;
  } catch (_e) {
    isSubframe = true;
  }
  const computeShortHash = (str) => {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(36).slice(0, 5);
  };
  const framePrefix = isSubframe ? `s${computeShortHash(liveUrlAtEntry || "sub")}` : "f0";
  const docEl = document && document.documentElement ? document.documentElement : null;
  const docState = (document && document.__nexusRefState) || null;
  const activeDocEpoch = Number(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-epoch")) ||
      (docState && docState.epoch) ||
      (typeof window !== "undefined" && window && window.__nexusRefEpoch) ||
      0
  );
  const activeUrlTag = String(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-url-tag")) ||
      (docState && docState.urlTag) ||
      ""
  );
  const activeDocUrl = String(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-url")) ||
      (docState && docState.url) ||
      liveUrlAtEntry ||
      ""
  );
  const activeDocPrefix = String(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-prefix")) ||
      (docState && docState.prefix) ||
      framePrefix
  );
  // Matches epoch-pinned refs like `f0_e3ab_12` or `s9x2k_e1c4_2` (legacy `f0_12` skips epoch check).
  const EPOCH_REF_RE = /^(f\d+|s[a-z0-9]+)_e(\d+)([a-z0-9]{2})_(\d+)$/i;

  // Pierces open and closed Shadow DOM roots in Chrome MV3 isolated worlds
  const getOpenOrClosedShadowRoot = (node) => {
    if (!node) return null;
    if (node.shadowRoot) return node.shadowRoot;
    try {
      if (typeof chrome !== "undefined" && chrome.dom && typeof chrome.dom.openOrClosedShadowRoot === "function") {
        return chrome.dom.openOrClosedShadowRoot(node) || null;
      }
    } catch (_e) {}
    return null;
  };

  // Recursively queries `rootNode` and nested open `shadowRoot` trees so Shadow DOM `[data-nexus-ref]`
  // handles stamped by `dom_extractor.js` (e.g. inside `<kat-checkbox>`) resolve accurately.
  const querySelectorAllDeep = (selector, rootNode = document) => {
    const results = [];
    const seen = new Set();
    const visitScope = (scope) => {
      if (!scope) return;
      const hasQsa = typeof scope.querySelectorAll === "function";
      if (hasQsa) {
        try {
          for (const match of scope.querySelectorAll(selector)) {
            if (match && !seen.has(match)) {
              seen.add(match);
              results.push(match);
            }
          }
        } catch (_e) {}
      }
      const walkChildren = (node) => {
        if (!node) return;
        if (!hasQsa && node !== scope && typeof node.matches === "function") {
          try {
            if (node.matches(selector) && !seen.has(node)) {
              seen.add(node);
              results.push(node);
            }
          } catch (_e) {}
        }
        const sr = getOpenOrClosedShadowRoot(node);
        if (sr) {
          visitScope(sr);
        }
        const kids = node.children || node.childNodes;
        if (kids && kids.length > 0) {
          for (const child of kids) {
            if (child && child.nodeType === 1) {
              walkChildren(child);
            }
          }
        } else if (node === document) {
          if (document.documentElement) walkChildren(document.documentElement);
          else if (document.body) walkChildren(document.body);
        }
      };
      walkChildren(scope);
    };
    visitScope(rootNode);
    return results;
  };

  // Returns the enclosing custom-element host when `el` sits inside an open `ShadowRoot` (else `null`).
  const getShadowHost = (el) => {
    if (!el) return null;
    if (typeof el.getRootNode === "function") {
      try {
        const root = el.getRootNode();
        if (root && root !== el && root.host && root.host !== el) return root.host;
      } catch (_e) {}
    }
    let curr = el;
    while (curr) {
      if (curr.host && curr.host !== curr) return curr.host;
      if (curr.parentElement && curr.parentElement.host && curr.parentElement.host !== curr) {
        return curr.parentElement.host;
      }
      curr = curr.parentElement || curr.parentNode || null;
    }
    return null;
  };

  const CONTROL_SELECTOR =
    'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="listbox"], [role="checkbox"], [role="radio"], [role="switch"], [contenteditable="true"]';

  // Ensures host-level attribute/state inheritance applies only to single-control components (e.g. `<kat-checkbox>`).
  const isSingleControlShadowHost = (host) => {
    const hostSr = getOpenOrClosedShadowRoot(host);
    if (!host || !hostSr) return false;
    const innerControls = querySelectorAllDeep(CONTROL_SELECTOR, hostSr);
    return innerControls.length <= 1;
  };

  // Returns all enclosing single-control shadow hosts from innermost to outermost (e.g. nested Katana/Lit wrappers).
  const getSingleControlShadowHosts = (el) => {
    const hosts = [];
    let curr = getShadowHost(el);
    while (curr && isSingleControlShadowHost(curr)) {
      hosts.push(curr);
      curr = getShadowHost(curr);
    }
    return hosts;
  };

  const resolveAriaLabelledBy = (el) => {
    const idsRaw = el && el.getAttribute ? (el.getAttribute("aria-labelledby") || "").trim() : "";
    if (!idsRaw) return "";
    const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
    const parts = [];
    for (const id of idsRaw.split(/\s+/)) {
      if (!id) continue;
      let target = null;
      try {
        if (root && typeof root.getElementById === "function") target = root.getElementById(id);
        else if (root && typeof root.querySelector === "function") {
          const esc =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(id)
              : id.replace(/["\\]/g, "");
          target = root.querySelector(`[id="${esc}"]`);
        }
        if (!target && typeof document.getElementById === "function") target = document.getElementById(id);
      } catch (_e) {}
      if (target && target.textContent) {
        const txt = target.textContent.replace(/\s+/g, " ").trim();
        if (txt) parts.push(txt);
      }
    }
    return parts.join(" ").trim();
  };

  const getSlottedLightDomText = (host) => {
    if (!host || !host.childNodes || host.childNodes.length === 0) return "";
    if (typeof host.querySelectorAll === "function") {
      try {
        if (host.querySelectorAll("input, textarea, select, form, table").length > 0) return "";
      } catch (_e) {}
    }
    const collectText = (node) => {
      if (!node) return "";
      if (node.nodeType === 3) return node.nodeValue || "";
      if (node.nodeType !== 1) return "";
      const cTag = (node.tagName || "").toUpperCase();
      if (cTag === "SCRIPT" || cTag === "STYLE" || cTag === "TEMPLATE") return "";
      if (node.hasAttribute && (node.hasAttribute("hidden") || node.getAttribute("aria-hidden") === "true")) return "";
      let out = "";
      if (node.childNodes) {
        for (const child of node.childNodes) out += collectText(child);
      }
      return out;
    };
    let combined = "";
    for (const child of host.childNodes) combined += collectText(child);
    const clean = combined.replace(/\s+/g, " ").trim();
    return clean && clean.length <= 240 ? clean : "";
  };

  const resolveShadowHostLabel = (el) => {
    let currHost = getShadowHost(el);
    while (currHost) {
      if (!isSingleControlShadowHost(currHost)) break;
      const attrLabel =
        (currHost.getAttribute && (currHost.getAttribute("label") || currHost.getAttribute("aria-label"))) || "";
      if (attrLabel.trim()) return attrLabel.replace(/\s+/g, " ").trim();
      const labelledBy = resolveAriaLabelledBy(currHost);
      if (labelledBy) return labelledBy;
      const slotted = getSlottedLightDomText(currHost);
      if (slotted) return slotted;
      const outerLbl = currHost.closest ? currHost.closest("label") : null;
      if (outerLbl && outerLbl.textContent) {
        const outerTxt = outerLbl.textContent.replace(/\s+/g, " ").trim();
        if (outerTxt && outerTxt.length <= 240) return outerTxt;
      }
      currHost = getShadowHost(currHost);
    }
    return "";
  };

  // Index every element stamped with `data-nexus-ref` across light DOM and open Shadow DOM roots
  const refElements = new Map();
  const stampedNodes = querySelectorAllDeep("[data-nexus-ref]", document);
  for (const node of stampedNodes) {
    const refAttr = node && typeof node.getAttribute === "function" ? node.getAttribute("data-nexus-ref") : null;
    if (refAttr) {
      refElements.set(refAttr, node);
    }
  }

  const SENSITIVE_FIELD_RE =
    /(?:\bcc[-_]|credit[-_ ]?card|card[-_ ]?number|\bcv[cv]\b|\bcsc\b|security[-_ ]?code|\bssn\b|social[-_ ]?security)/i;
  const BLOCKED_INPUT_TYPES = new Set(["password", "hidden", "file", "submit", "button", "reset", "image"]);
  const SEARCH_SIGNAL_RE = /\b(?:search|filter|keywords?|query|job\s*titles?|find\s+(?:jobs?|roles?|items?|results?|people|companies|openings?))\b/i;
  const MUTATING_SEARCH_CTX_RE =
    /\b(?:send|submit|save|publish|relist|appeal|pay|payment|checkout|order|purchase|delete|remove|transfer|withdraw|password|login|sign\s*in|sign\s*up|register|comment|reply|compose|create|unsubscribe)\b/i;
  // Intentionally omit `\b` so camelCase inline handlers like `submitPostForm()` or `saveDraft()` are blocked
  const MUTATING_HANDLER_RE = /(?:submit|fetch|xmlhttprequest|axios|post|delete|save|send|checkout|purchase)/i;

  // Resolves owning `<form>` via DOM `.form`, explicit `form="<id>"`, or nearest ancestor `<form>`.
  const resolveOwnerForm = (el) => {
    if (!el) return null;
    if (el.form) return el.form;
    const formAttr = el.getAttribute && el.getAttribute("form");
    if (typeof formAttr === "string" && formAttr.trim()) {
      const cleanId = formAttr.trim();
      try {
        if (typeof document.getElementById === "function") {
          const byId = document.getElementById(cleanId);
          if (byId) return byId;
        }
        if (typeof document.querySelector === "function") {
          const safeId =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(cleanId)
              : cleanId.replace(/["\\]/g, "");
          const bySel = document.querySelector(`form[id="${safeId}"]`);
          if (bySel) return bySel;
        }
      } catch (_e) {}
      return null;
    }
    return el.closest ? el.closest("form") : null;
  };

  // Detects an adjacent safe search button (e.g. HiringCafe's magnifying-glass "Search jobs")
  // next to a combobox/text input that lacks a literal "search" placeholder.
  const hasAdjacentSearchButton = (el) => {
    let curr = el && el.parentElement;
    for (let depth = 0; curr && depth < 3; depth += 1) {
      const cTag = (curr.tagName || "").toUpperCase();
      if (cTag === "BODY" || cTag === "HTML" || cTag === "MAIN") break;
      const nearbyInputs = querySelectorAllDeep('input:not([type="hidden"]), textarea', curr);
      if (nearbyInputs.length > 3) break;
      const nearbyBtns = querySelectorAllDeep('button, [role="button"], input[type="submit"]', curr);
      for (const btn of nearbyBtns) {
        if (!btn || btn === el) continue;
        const btnText = [
          btn.textContent || "",
          (btn.getAttribute && btn.getAttribute("aria-label")) || "",
          (btn.getAttribute && btn.getAttribute("title")) || "",
          typeof btn.value === "string" ? btn.value : "",
        ]
          .join(" ")
          .replace(/\s+/g, " ")
          .trim();
        if (btnText && /\bsearch\b/i.test(btnText) && !MUTATING_SEARCH_CTX_RE.test(btnText)) {
          return true;
        }
      }
      curr = curr.parentElement;
    }
    return false;
  };

  // Verifies an `<input>` is strictly safe for synthetic `Enter` search/filter triggering (zero POST/un-methoded submits).
  const evaluateSafeSearchTrigger = (el, inputType, roleAttr, shadowHosts, label) => {
    if (inputType !== "search" && inputType !== "text") {
      return { ok: false, reason: `Input type '${inputType}' is not eligible for client-side search triggering.` };
    }
    const signalParts = [
      el.getAttribute && el.getAttribute("placeholder"),
      el.getAttribute && el.getAttribute("aria-placeholder"),
      el.getAttribute && el.getAttribute("aria-label"),
      el.getAttribute && el.getAttribute("name"),
      el.id,
      el.getAttribute && el.getAttribute("data-testid"),
      ...shadowHosts.flatMap((h) => [
        h.getAttribute && h.getAttribute("label"),
        h.getAttribute && h.getAttribute("aria-label"),
        h.getAttribute && h.getAttribute("name"),
      ]),
      label,
    ]
      .filter(Boolean)
      .join(" ");
    const hasSearchIdentity =
      inputType === "search" ||
      roleAttr === "searchbox" ||
      SEARCH_SIGNAL_RE.test(signalParts) ||
      ((roleAttr === "combobox" || inputType === "text") && hasAdjacentSearchButton(el));
    if (!hasSearchIdentity) {
      return {
        ok: false,
        reason: "Input does not identify as a search/filter control (requires type='search', role='searchbox', or search/filter label/placeholder).",
      };
    }
    if (MUTATING_SEARCH_CTX_RE.test(signalParts)) {
      return { ok: false, reason: "Input context matches a mutating, messaging, payment, or auth keyword." };
    }
    // Block inline key/form handlers that mention mutating network calls or form submission
    for (const hAttr of ["onkeydown", "onkeypress", "onkeyup", "onsubmit", "formaction", "formmethod"]) {
      const hVal = ((el.getAttribute && el.getAttribute(hAttr)) || "").trim().toLowerCase();
      if (!hVal) continue;
      if (hAttr === "formmethod" && hVal !== "get") {
        return { ok: false, reason: `Input specifies non-GET formmethod='${hVal}'.` };
      }
      if (hAttr === "formaction" && hVal.startsWith("javascript:")) {
        return { ok: false, reason: "Input specifies javascript: formaction." };
      }
      if (MUTATING_HANDLER_RE.test(hVal)) {
        return { ok: false, reason: `Input attribute '${hAttr}' contains a potentially mutating handler.` };
      }
    }

    const ownerForm = resolveOwnerForm(el);
    if (ownerForm) {
      // Never weaken hard block against POST or un-methoded `<form>` auto-submission
      const formMethod = ((ownerForm.getAttribute && ownerForm.getAttribute("method")) || "").trim().toLowerCase();
      if (formMethod !== "get") {
        return {
          ok: false,
          reason: `Owning <form> has method='${formMethod || "(omitted)"}'; only explicit method='get' or formless client-side search inputs are allowed.`,
        };
      }
      const formAction = ((ownerForm.getAttribute && ownerForm.getAttribute("action")) || "").trim().toLowerCase();
      if (formAction.startsWith("javascript:")) {
        return { ok: false, reason: "Owning <form> has unsafe javascript: action." };
      }
      const formOnSubmit = ((ownerForm.getAttribute && ownerForm.getAttribute("onsubmit")) || "").trim().toLowerCase();
      if (formOnSubmit && MUTATING_HANDLER_RE.test(formOnSubmit)) {
        return { ok: false, reason: "Owning <form> has a potentially mutating onsubmit handler." };
      }
      // Reject `<form method="get">` containing sensitive password, file, payment, or SSN inputs
      const formControls = querySelectorAllDeep("input, textarea, select", ownerForm);
      for (const fc of formControls) {
        const fcTag = (fc.tagName || "").toUpperCase();
        const fcType = ((fc.getAttribute && fc.getAttribute("type")) || fc.type || "").toLowerCase();
        if (fcTag === "INPUT" && (fcType === "password" || fcType === "file")) {
          return { ok: false, reason: "Owning <form> contains a password or file input." };
        }
        const fcHay = [
          fc.getAttribute && fc.getAttribute("autocomplete"),
          fc.getAttribute && fc.getAttribute("name"),
          fc.id,
          fc.getAttribute && fc.getAttribute("aria-label"),
          fc.getAttribute && fc.getAttribute("placeholder"),
        ]
          .filter(Boolean)
          .join(" ");
        if (fcHay && SENSITIVE_FIELD_RE.test(fcHay)) {
          return { ok: false, reason: "Owning <form> contains a sensitive payment/SSN field." };
        }
      }
    }
    return { ok: true, reason: "" };
  };

  // Dispatches synthetic Enter key sequence (plus `search` event for `type="search"`) without calling `form.submit()`.
  const dispatchSearchEnterEvents = (el, inputType) => {
    if (!el || typeof el.dispatchEvent !== "function") return;
    for (const evtName of ["keydown", "keypress", "keyup"]) {
      const init = {
        key: "Enter",
        code: "Enter",
        keyCode: 13,
        which: 13,
        bubbles: true,
        cancelable: true,
        composed: true,
      };
      try {
        // Assign only keyboard-specific fields onto `new Event(...)`; `bubbles`/`cancelable`/`composed` are read-only getters
        const evt =
          typeof KeyboardEvent === "function"
            ? new KeyboardEvent(evtName, init)
            : typeof Event === "function"
            ? Object.assign(new Event(evtName, { bubbles: true, cancelable: true, composed: true }), {
                key: "Enter",
                code: "Enter",
                keyCode: 13,
                which: 13,
              })
            : { type: evtName, ...init };
        el.dispatchEvent(evt);
      } catch (_e) {}
    }
    if (inputType === "search") {
      try {
        const sEvt =
          typeof Event === "function"
            ? new Event("search", { bubbles: true, composed: true })
            : { type: "search", bubbles: true, composed: true };
        el.dispatchEvent(sEvt);
      } catch (_e) {}
    }
  };

  // Dispatches bubbling, shadow-boundary-crossing (`composed: true`) `input` and `change` events.
  // Native `<input>` `change` events default to `composed: false` and stop at `#shadow-root`,
  // so `composed: true` is required for Lit / Katana / Polaris / React light-DOM listeners.
  const dispatchInputAndChange = (el) => {
    if (!el || typeof el.dispatchEvent !== "function") return;
    for (const evtName of ["input", "change"]) {
      try {
        const evt =
          typeof Event === "function"
            ? new Event(evtName, { bubbles: true, composed: true })
            : { type: evtName, bubbles: true, composed: true };
        el.dispatchEvent(evt);
      } catch (_e) {}
    }
  };

  // Dispatches a bubbling, shadow-crossing `beforeinput` or `input` `InputEvent` and returns
  // whether a listener canceled it (indicating a controlled editor claimed ownership).
  const dispatchContentEditableInputEvent = (el, evtName, inputType, data) => {
    if (!el || typeof el.dispatchEvent !== "function") return { dispatched: false, canceled: false };
    const cancelable = evtName === "beforeinput";
    const init = { bubbles: true, cancelable, composed: true, inputType, data };
    try {
      const evt =
        typeof InputEvent === "function"
          ? new InputEvent(evtName, init)
          : typeof Event === "function"
          ? Object.assign(new Event(evtName, { bubbles: true, cancelable, composed: true }), { inputType, data })
          : {
              type: evtName,
              ...init,
              defaultPrevented: false,
              preventDefault() {
                this.defaultPrevented = true;
              },
            };
      const dispatchRet = el.dispatchEvent(evt);
      return { dispatched: true, canceled: dispatchRet === false || Boolean(evt && evt.defaultPrevented) };
    } catch (_e) {
      return { dispatched: false, canceled: false };
    }
  };

  // Normalizes CRLF/CR line endings, NBSP (`\u00a0`), and zero-width caret anchors (`\u200b`)
  // emitted by rich-text editors (Lexical/Slate/Draft.js) while keeping duplicates distinct.
  const normalizeEditableText = (val) =>
    String(val ?? "")
      .replace(/\r\n?/g, "\n")
      .replace(/\u00a0/g, " ")
      .replace(/\u200b/g, "");

  // Verifies whether a contenteditable element matches `expected` across Chrome's `<br>`/`<div>`/`<p>` line-break quirks.
  const editableMatchesValue = (el, expected) => {
    const expNorm = normalizeEditableText(expected);
    const tcNorm = normalizeEditableText(el && el.textContent);
    if (expNorm === "") return tcNorm.replace(/\n/g, "").trim() === "";
    if (tcNorm === expNorm) return true;
    if (el && typeof el.innerText === "string" && normalizeEditableText(el.innerText) === expNorm) return true;
    if (expNorm.includes("\n") && tcNorm === expNorm.replace(/\n/g, "")) return true;
    return false;
  };

  // Resolves the focused element inside `el`'s own light/shadow root (`document.activeElement` retargets to the host).
  const getActiveElementInRoot = (el) => {
    try {
      const root = el && typeof el.getRootNode === "function" ? el.getRootNode() : null;
      if (root && root.activeElement !== undefined && root.activeElement !== null) return root.activeElement;
    } catch (_e) {}
    return typeof document !== "undefined" ? document.activeElement : null;
  };

  const RICH_EDITOR_TAGS = new Set(["SHREDDIT-COMPOSER", "REDDIT-RTE", "SHREDDIT-RTE"]);
  const RICH_EDITOR_CLASSES = [
    "ProseMirror",
    "tiptap",
    "public-DraftEditor-content",
    "DraftEditor-root",
    "ql-editor",
    "ck-editor__editable",
    "cm-content",
  ];
  const hasClassToken = (node, token) => {
    if (!node) return false;
    if (node.classList && typeof node.classList.contains === "function") {
      return node.classList.contains(token);
    }
    const raw = typeof node.className === "string" ? node.className : "";
    return raw ? raw.split(/\s+/).includes(token) : false;
  };

  // Detects controlled rich-text editors (Lexical, Slate, ProseMirror/Tiptap, Draft.js, Quill, CKEditor,
  // CodeMirror 6, Reddit Shreddit) that intercept `paste` / `beforeinput` into internal state trees.
  const isManagedRichEditor = (el) => {
    let curr = el;
    for (let depth = 0; curr && depth < 6; depth += 1) {
      const cTag = (curr.tagName || "").toUpperCase();
      if (cTag === "BODY" || cTag === "HTML") break;
      if (RICH_EDITOR_TAGS.has(cTag)) return true;
      if (typeof curr.getAttribute === "function") {
        if (
          curr.getAttribute("data-lexical-editor") === "true" ||
          curr.getAttribute("data-slate-editor") === "true" ||
          curr.getAttribute("data-slate-node") !== null ||
          curr.getAttribute("data-contents") === "true"
        ) {
          return true;
        }
      }
      for (const cls of RICH_EDITOR_CLASSES) {
        if (hasClassToken(curr, cls)) return true;
      }
      // Cross shadow boundaries (e.g., Reddit `reddit-rte` nested inside `shreddit-composer`)
      const nextParent =
        curr.parentElement || (curr.parentNode && curr.parentNode.nodeType === 1 ? curr.parentNode : null);
      curr = nextParent || getShadowHost(curr);
    }
    return false;
  };

  // Selects all existing content so fills replace rather than append. Calls `execCommand("selectAll")`
  // only when `el` is actually focused inside its root (never on unfocused tabs, where it would select the page),
  // then dispatches `selectionchange` synchronously so Lexical/ProseMirror/Slate sync selection before paste/delete.
  const selectEditableContents = (el, useSelectAllCommand) => {
    let selectedViaExec = false;
    const isFocused = getActiveElementInRoot(el) === el;
    const inShadow = Boolean(getShadowHost(el));
    const hasWindowSel = typeof window !== "undefined" && typeof window.getSelection === "function";
    const sel = hasWindowSel ? window.getSelection() : null;
    if (
      useSelectAllCommand &&
      isFocused &&
      typeof document !== "undefined" &&
      typeof document.execCommand === "function"
    ) {
      try {
        const ok = Boolean(document.execCommand("selectAll", false, null));
        if (ok) {
          const hasRange = !sel || sel.rangeCount === undefined || sel.rangeCount > 0;
          const anchorOk =
            inShadow ||
            !sel ||
            !sel.anchorNode ||
            typeof el.contains !== "function" ||
            sel.anchorNode === el ||
            el.contains(sel.anchorNode);
          selectedViaExec = hasRange && anchorOk;
        }
      } catch (_e) {
        selectedViaExec = false;
      }
    }
    if (
      !selectedViaExec &&
      typeof document !== "undefined" &&
      typeof document.createRange === "function" &&
      sel &&
      typeof sel.removeAllRanges === "function" &&
      typeof sel.addRange === "function"
    ) {
      try {
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
      } catch (_e) {}
    }
    if (
      useSelectAllCommand &&
      typeof document !== "undefined" &&
      typeof document.dispatchEvent === "function" &&
      typeof Event === "function"
    ) {
      try {
        document.dispatchEvent(new Event("selectionchange"));
      } catch (_e) {}
    }
  };

  // Dispatches a single atomic plain-text `ClipboardEvent("paste")` (`text/plain` only, never `text/html`).
  // Controlled editors parse `\n`/`\n\n` into proper paragraphs/line breaks and call `preventDefault()`
  // synchronously when they take ownership—even when DOM reconciliation runs on a later microtask.
  const dispatchPlainTextPaste = (el, strVal) => {
    if (
      typeof DataTransfer !== "function" ||
      typeof ClipboardEvent !== "function" ||
      typeof el.dispatchEvent !== "function"
    ) {
      return { dispatched: false, consumed: false };
    }
    try {
      const dt = new DataTransfer();
      dt.setData("text/plain", strVal);
      const pasteEvt = new ClipboardEvent("paste", {
        clipboardData: dt,
        bubbles: true,
        cancelable: true,
        composed: true,
      });
      const dispatchRet = el.dispatchEvent(pasteEvt);
      const canceled = dispatchRet === false || Boolean(pasteEvt.defaultPrevented);
      return { dispatched: true, consumed: canceled || editableMatchesValue(el, strVal) };
    } catch (_e) {
      return { dispatched: false, consumed: false };
    }
  };

  // Runs `document.execCommand` while recording `beforeinput` Event references and `input` delivery in capture phase.
  // Checking `evt.defaultPrevented` AFTER `execCommand` returns catches editors that call `preventDefault()` +
  // `stopPropagation()` and update the DOM asynchronously, preventing duplicate fallback insertions.
  const execCommandWithSpies = (el, cmd, arg) => {
    const canSpy = typeof el.addEventListener === "function" && typeof el.removeEventListener === "function";
    const observedBeforeInputs = [];
    let sawInput = false;
    const beforeInputSpy = (evt) => {
      if (evt) observedBeforeInputs.push(evt);
    };
    const inputSpy = () => {
      sawInput = true;
    };
    if (canSpy) {
      try {
        el.addEventListener("beforeinput", beforeInputSpy, true);
        el.addEventListener("input", inputSpy, true);
      } catch (_e) {}
    }
    let execOk = false;
    try {
      execOk = Boolean(document.execCommand(cmd, false, arg));
    } catch (_e) {
      execOk = false;
    } finally {
      if (canSpy) {
        try {
          el.removeEventListener("beforeinput", beforeInputSpy, true);
          el.removeEventListener("input", inputSpy, true);
        } catch (_e) {}
      }
    }
    const beforeInputPrevented = observedBeforeInputs.some((evt) => Boolean(evt && evt.defaultPrevented));
    return { execOk, beforeInputPrevented, sawInput };
  };

  // Emits post-mutation notification events for plain/Angular contenteditable controls (never on controlled editors
  // that already consumed `paste` or prevented `beforeinput`). Skips synthetic `input` when native `input` already fired.
  const dispatchPostEditableEvents = (el, ceInputType, eventData, emitInput) => {
    if (emitInput) {
      dispatchContentEditableInputEvent(el, "input", ceInputType, eventData);
    }
    if (typeof el.dispatchEvent === "function") {
      try {
        const kuInit = { bubbles: true, composed: true, key: "Unidentified", code: "" };
        const kuEvt =
          typeof KeyboardEvent === "function"
            ? new KeyboardEvent("keyup", kuInit)
            : typeof Event === "function"
            ? Object.assign(new Event("keyup", { bubbles: true, composed: true }), { key: "Unidentified", code: "" })
            : { type: "keyup", ...kuInit };
        el.dispatchEvent(kuEvt);
      } catch (_e) {}
      try {
        const chEvt =
          typeof Event === "function"
            ? new Event("change", { bubbles: true, composed: true })
            : { type: "change", bubbles: true, composed: true };
        el.dispatchEvent(chEvt);
      } catch (_e) {}
    }
  };

  // Synchronizes reactive `.checked` / `checked` / `aria-checked` state on a single-control shadow host
  // (e.g. `<kat-checkbox>`, `<s-checkbox>`, `<sl-checkbox>`) if inner input interaction did not already flip it.
  const syncShadowHostToggleState = (host, targetBool) => {
    if (!host) return;
    let hostMutated = false;
    const hadCheckedAttr = Boolean(host.hasAttribute && host.hasAttribute("checked"));
    const hasCheckedProp = "checked" in host;
    if (hasCheckedProp && Boolean(host.checked) !== targetBool) {
      try {
        host.checked = targetBool;
        hostMutated = true;
      } catch (_e) {}
    }
    if (typeof host.setAttribute === "function") {
      if (targetBool && hasCheckedProp && !hadCheckedAttr) {
        host.setAttribute("checked", "");
        hostMutated = true;
      } else if (!targetBool && hadCheckedAttr && typeof host.removeAttribute === "function") {
        host.removeAttribute("checked");
        hostMutated = true;
      }
      if (
        host.hasAttribute &&
        host.hasAttribute("aria-checked") &&
        (host.getAttribute("aria-checked") === "true") !== targetBool
      ) {
        host.setAttribute("aria-checked", targetBool ? "true" : "false");
        hostMutated = true;
      }
    }
    if (hostMutated) {
      dispatchInputAndChange(host);
    }
  };

  // Highlight draft-filled controls in Chrome so the user can visually verify before submitting
  const highlightFilledElement = (el) => {
    if (!el) return;
    try {
      if (el.style) {
        el.style.outline = "2px solid #0284c7";
        el.style.outlineOffset = "1px";
        el.style.boxShadow = "0 0 0 3px rgba(2, 132, 199, 0.2)";
      }
      if (typeof el.setAttribute === "function") {
        el.setAttribute("data-nexus-filled", "true");
        if (!el.getAttribute("title")) {
          el.setAttribute("title", "Draft-filled by Nexus — review before submitting");
        }
      }
    } catch (_e) {}
  };

  const highlightControlAndHost = (el, shadowHosts) => {
    highlightFilledElement(el);
    for (const h of shadowHosts || []) {
      highlightFilledElement(h);
    }
  };

  const resolveFieldLabel = (el) => {
    const aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim();
    const labelledBy = resolveAriaLabelledBy(el);
    if (labelledBy) return labelledBy.slice(0, 80);
    const parentLbl = el.closest ? el.closest("label") : null;
    if (parentLbl && parentLbl.textContent) {
      const lblTxt = parentLbl.textContent.replace(/\s+/g, " ").trim();
      if (lblTxt) return lblTxt.slice(0, 80);
    }
    const hostLbl = resolveShadowHostLabel(el);
    if (hostLbl) return hostLbl.slice(0, 80);
    const ph = el.getAttribute && el.getAttribute("placeholder");
    if (ph && ph.trim()) return ph.trim();
    const directName = el.getAttribute && el.getAttribute("name");
    if (directName) return directName;
    for (const h of getSingleControlShadowHosts(el)) {
      const hName = h.getAttribute && h.getAttribute("name");
      if (hName) return hName;
    }
    return "";
  };

  const parseBoolValue = (raw) => {
    if (typeof raw === "boolean") return raw;
    if (typeof raw === "number") return raw === 1 ? true : raw === 0 ? false : null;
    const norm = String(raw ?? "").trim().toLowerCase();
    if (["true", "yes", "1", "checked", "on"].includes(norm)) return true;
    if (["false", "no", "0", "unchecked", "off"].includes(norm)) return false;
    return null;
  };

  // Fail-closed Compare-And-Swap (CAS) guard: rejects epoch-pinned refs if another agent re-indexed
  // the frame or if the tab URL navigated since the ref was stamped (returns null when safe or legacy).
  const evaluateStaleRef = (refId, el) => {
    const m = String(refId || "").match(EPOCH_REF_RE);
    const parsed = m ? { prefix: m[1].toLowerCase(), epoch: Number(m[2]), urlTag: m[3].toLowerCase() } : null;
    const belongsToThisFrame = parsed
      ? (!isSubframe && parsed.prefix === "f0") ||
        (isSubframe && (parsed.prefix === framePrefix.toLowerCase() || parsed.prefix === activeDocPrefix.toLowerCase()))
      : false;

    if (!el) {
      if (
        parsed &&
        belongsToThisFrame &&
        (activeDocEpoch === 0 ||
          parsed.epoch !== activeDocEpoch ||
          (activeUrlTag && parsed.urlTag !== activeUrlTag.toLowerCase()))
      ) {
        return {
          ref: refId,
          status: "stale_ref",
          reason: `Stale ref '${refId}' (tab was re-indexed or navigated; current epoch e${activeDocEpoch}${activeUrlTag || ""} on '${liveUrlAtEntry || activeDocUrl}'). Re-run read_browser_tabs(include_refs=True) before filling.`,
        };
      }
      return null;
    }

    const stampedUrl = (el.getAttribute && el.getAttribute("data-nexus-ref-url")) || "";
    if (stampedUrl && liveUrlAtEntry && stampedUrl !== liveUrlAtEntry) {
      return {
        ref: refId,
        status: "stale_ref",
        tag: (el.tagName || "").toUpperCase(),
        label: resolveFieldLabel(el),
        reason: `Stale ref '${refId}': tab URL changed after ref was stamped (expected '${stampedUrl}', current '${liveUrlAtEntry}'). Re-run read_browser_tabs(include_refs=True) before filling.`,
      };
    }
    if (
      parsed &&
      activeDocEpoch > 0 &&
      (parsed.epoch !== activeDocEpoch || (activeUrlTag && parsed.urlTag !== activeUrlTag.toLowerCase()))
    ) {
      return {
        ref: refId,
        status: "stale_ref",
        tag: (el.tagName || "").toUpperCase(),
        label: resolveFieldLabel(el),
        reason: `Stale ref '${refId}' from epoch e${parsed.epoch}${parsed.urlTag} (current epoch e${activeDocEpoch}${activeUrlTag}). Re-run read_browser_tabs(include_refs=True) before filling.`,
      };
    }
    return null;
  };

  for (const [refId, rawValue] of Object.entries(safeFieldsMap)) {
    const el = refElements.get(refId);
    const staleOutcome = evaluateStaleRef(refId, el);
    if (staleOutcome) {
      outcomes[refId] = staleOutcome;
      continue;
    }
    if (!el) continue;

    const tag = (el.tagName || "").toUpperCase();
    const label = resolveFieldLabel(el);
    const shadowHosts = getSingleControlShadowHosts(el);
    const inputType = tag === "INPUT" ? (el.getAttribute("type") || el.type || "text").toLowerCase() : "";

    // Safety Guard 1: Block forbidden input/button types (passwords, string-filled files, submit buttons)
    if (tag === "INPUT" && BLOCKED_INPUT_TYPES.has(inputType)) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason:
          inputType === "file"
            ? "Input type 'file' is hard-blocked from string fields; pass allowlisted local file paths via 'files'."
            : `Input type '${inputType}' is hard-blocked from automated filling.`,
      };
      continue;
    }

    const roleAttr = (el.getAttribute && (el.getAttribute("role") || "").toLowerCase()) || "";
    const hasPopup = (el.getAttribute && (el.getAttribute("aria-haspopup") || "").toLowerCase()) || "";
    const isInteractiveAriaButton =
      ["checkbox", "radio", "switch", "combobox"].includes(roleAttr) || hasPopup === "listbox";

    const NON_FILLABLE_CLICK_ROLES = new Set([
      "button",
      "tab",
      "menuitem",
      "menuitemcheckbox",
      "menuitemradio",
      "treeitem",
      "option",
      "link",
    ]);
    if (
      tag === "A" ||
      tag === "SUMMARY" ||
      (tag === "BUTTON" && !isInteractiveAriaButton) ||
      (!isInteractiveAriaButton && NON_FILLABLE_CLICK_ROLES.has(roleAttr))
    ) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason: "Navigation, button, menu, tab, and submit controls cannot be filled by draft automation.",
      };
      continue;
    }

    // Safety Guard 2: Block disabled/readonly controls (including single-control shadow host state)
    const isHostDisabled = shadowHosts.some((h) =>
      Boolean(
        Boolean(h.disabled) ||
          Boolean(h.readOnly) ||
          (h.hasAttribute && (h.hasAttribute("disabled") || h.hasAttribute("readonly"))) ||
          (h.getAttribute && h.getAttribute("aria-disabled") === "true")
      )
    );
    if (
      isHostDisabled ||
      Boolean(el.disabled) ||
      Boolean(el.readOnly) ||
      (el.hasAttribute && (el.hasAttribute("disabled") || el.hasAttribute("readonly"))) ||
      (el.getAttribute && el.getAttribute("aria-disabled") === "true")
    ) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason: "Control is disabled or read-only.",
      };
      continue;
    }

    // Safety Guard 3: Block sensitive payment card / CVV / SSN heuristics (across control and shadow hosts)
    const sensitivityHaystack = [
      el.getAttribute && el.getAttribute("autocomplete"),
      el.getAttribute && el.getAttribute("name"),
      el.id,
      el.getAttribute && el.getAttribute("aria-label"),
      el.getAttribute && el.getAttribute("placeholder"),
      ...shadowHosts.flatMap((h) => [
        h.getAttribute && h.getAttribute("autocomplete"),
        h.getAttribute && h.getAttribute("name"),
        h.id,
        h.getAttribute && h.getAttribute("label"),
        h.getAttribute && h.getAttribute("aria-label"),
      ]),
      label,
    ]
      .filter(Boolean)
      .join(" ");
    if (SENSITIVE_FIELD_RE.test(sensitivityHaystack)) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason: "Sensitive payment or SSN field is hard-blocked from automated filling.",
      };
      continue;
    }

    // Fill Path A: Native checkbox or radio input
    if (tag === "INPUT" && (inputType === "checkbox" || inputType === "radio")) {
      const targetBool = parseBoolValue(rawValue);
      if (targetBool === null) {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: `Expected boolean value for ${inputType}, got '${String(rawValue)}'.`,
        };
        continue;
      }
      if (inputType === "radio" && !targetBool) {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: "Radio buttons cannot be unchecked directly; set the desired option to true instead.",
        };
        continue;
      }

      const hostNeedsSync = shadowHosts.some((h) => {
        if (!("checked" in h) && !(h.hasAttribute && h.hasAttribute("checked"))) return false;
        const hVal =
          typeof h.checked === "boolean" ? h.checked : Boolean(h.hasAttribute && h.hasAttribute("checked"));
        return hVal !== targetBool;
      });
      const currChecked = Boolean(el.checked);
      // Resolve associated `<label>` for custom visually hidden checkboxes/radios (LinkedIn/Wellfound/Handshake)
      let assocLabel = el.closest ? el.closest("label") : null;
      if (!assocLabel && el.id && typeof document.querySelector === "function") {
        try {
          const safeId =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(el.id)
              : el.id.replace(/["\\]/g, "");
          const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
          assocLabel =
            (root && typeof root.querySelector === "function" && root.querySelector(`label[for="${safeId}"]`)) ||
            document.querySelector(`label[for="${safeId}"]`);
        } catch (_e) {}
      }

      if (currChecked !== targetBool || hostNeedsSync) {
        if (currChecked !== targetBool) {
          if (typeof el.click === "function") {
            el.click();
          }
          // Retry via associated `<label>` click when custom overlays intercept direct hidden-input clicks
          if (Boolean(el.checked) !== targetBool && assocLabel && typeof assocLabel.click === "function") {
            assocLabel.click();
          }
          if (Boolean(el.checked) !== targetBool) {
            try {
              const proto = typeof HTMLInputElement !== "undefined" ? HTMLInputElement.prototype : null;
              const desc = proto ? Object.getOwnPropertyDescriptor(proto, "checked") : null;
              if (desc && typeof desc.set === "function") {
                desc.set.call(el, targetBool);
              } else {
                el.checked = targetBool;
              }
            } catch (_e) {
              el.checked = targetBool;
            }
            dispatchInputAndChange(el);
          } else if (shadowHosts.length > 0) {
            // Re-dispatch composed input/change across shadow boundary when native click() toggled the inner input
            dispatchInputAndChange(el);
          }
        }
        for (const h of shadowHosts) {
          syncShadowHostToggleState(h, targetBool);
        }
      }
      highlightControlAndHost(assocLabel || el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: Boolean(el.checked),
      };
      continue;
    }

    // Fill Path B: Native <select> dropdown (match by value, exact label, or partial label)
    if (tag === "SELECT") {
      const desired = String(rawValue ?? "").trim();
      const desiredLow = desired.toLowerCase();
      const options = Array.from(el.querySelectorAll("option"));
      let matchedOpt =
        options.find((o) => String(o.getAttribute("value") ?? o.value ?? "").trim().toLowerCase() === desiredLow) ||
        options.find((o) => (o.textContent || "").replace(/\s+/g, " ").trim().toLowerCase() === desiredLow) ||
        options.find(
          (o) => desiredLow && (o.textContent || "").replace(/\s+/g, " ").trim().toLowerCase().includes(desiredLow)
        );

      if (!matchedOpt) {
        const available = options
          .map((o) => (o.textContent || o.getAttribute("value") || "").replace(/\s+/g, " ").trim())
          .filter(Boolean)
          .slice(0, 20);
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: `Option '${desired}' not found. Available: ${available.join(" | ") || "(none)"}`,
        };
        continue;
      }

      const optVal =
        matchedOpt.getAttribute("value") !== null
          ? matchedOpt.getAttribute("value")
          : (matchedOpt.textContent || "").trim();
      for (const o of options) {
        o.selected = o === matchedOpt;
      }
      try {
        const proto = typeof HTMLSelectElement !== "undefined" ? HTMLSelectElement.prototype : null;
        const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
        if (desc && typeof desc.set === "function") {
          desc.set.call(el, optVal);
        } else {
          el.value = optVal;
        }
      } catch (_e) {
        el.value = optVal;
      }
      dispatchInputAndChange(el);
      highlightControlAndHost(el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: (matchedOpt.textContent || optVal).replace(/\s+/g, " ").trim(),
      };
      continue;
    }

    // Fill Path C: Native text/email/url/tel/number/date <input> or <textarea>
    if (tag === "INPUT" || tag === "TEXTAREA") {
      const strVal = String(rawValue ?? "");
      const prevVal = typeof el.value === "string" ? el.value : "";
      if (typeof el.focus === "function") {
        try {
          el.focus();
        } catch (_e) {}
      }
      try {
        const proto =
          tag === "TEXTAREA"
            ? typeof HTMLTextAreaElement !== "undefined"
              ? HTMLTextAreaElement.prototype
              : null
            : typeof HTMLInputElement !== "undefined"
            ? HTMLInputElement.prototype
            : null;
        const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
        if (desc && typeof desc.set === "function") {
          desc.set.call(el, strVal);
        } else {
          el.value = strVal;
        }
      } catch (_e) {
        el.value = strVal;
      }
      // Reset React 16-19 internal `_valueTracker` to the pre-fill value so controlled inputs register a dirty delta
      if (el._valueTracker && typeof el._valueTracker.setValue === "function") {
        try {
          el._valueTracker.setValue(prevVal);
        } catch (_e) {}
      }
      dispatchInputAndChange(el);
      highlightControlAndHost(el, shadowHosts);
      const outcome = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: strVal,
      };
      let searchWillDefer = false;
      if (shouldTriggerSearch && tag === "INPUT") {
        const check = evaluateSafeSearchTrigger(el, inputType, roleAttr, shadowHosts, label);
        if (check.ok) {
          if (deferSearchEnter) {
            outcome.search_deferred = true;
            searchWillDefer = true;
          } else {
            dispatchSearchEnterEvents(el, inputType);
            outcome.search_triggered = true;
            outcome.trigger_method = "enter_event";
          }
        } else {
          outcome.search_triggered = false;
          outcome.trigger_status = "blocked";
          outcome.trigger_reason = check.reason;
        }
      }
      // Detect typeahead/autocomplete inputs (including plain <input> widgets lacking ARIA combobox attributes)
      // so eager `blur()` never closes suggestion popups (e.g. Wellfound Company lookup) before option click.
      const ariaAuto = ((el.getAttribute && el.getAttribute("aria-autocomplete")) || "").trim().toLowerCase();
      const autoAttr = ((el.getAttribute && el.getAttribute("autocomplete")) || "").trim().toLowerCase();
      const hasDatalist = Boolean(el.getAttribute && el.getAttribute("list"));
      const typeaheadHaystack = [
        (el.getAttribute && el.getAttribute("placeholder")) || "",
        (el.getAttribute && el.getAttribute("aria-label")) || "",
        (el.getAttribute && el.getAttribute("name")) || "",
        label || "",
      ].join(" ");
      const TYPEAHEAD_HINT_RE =
        /\b(search|typeahead|autocomplete|select or create|type to|company|organization|employer|school|university|skill|location|city)\b/i;
      const isAutocompleteLikeInput =
        tag === "INPUT" &&
        (roleAttr === "combobox" ||
          hasPopup === "listbox" ||
          (ariaAuto !== "" && ariaAuto !== "none") ||
          hasDatalist ||
          autoAttr === "off" ||
          TYPEAHEAD_HINT_RE.test(typeaheadHaystack));
      let shouldBlur;
      if (options && options.blur_after_fill === true) {
        shouldBlur = !searchWillDefer;
      } else if (options && options.blur_after_fill === false) {
        shouldBlur = false;
      } else {
        shouldBlur = !searchWillDefer && !isAutocompleteLikeInput;
      }
      // Attach `prev_value` & `blurred` so `background.js` can mirror `_valueTracker` reset in the MAIN world
      outcome.prev_value = prevVal;
      outcome.blurred = Boolean(shouldBlur);
      // Emit blur/focusout when `shouldBlur` is true so inline blur-saved editors (e.g. Handshake Projects) persist
      if (shouldBlur) {
        if (typeof el.blur === "function") {
          try {
            el.blur();
          } catch (_e) {}
        }
        if (typeof el.dispatchEvent === "function") {
          for (const [bName, bBubbles] of [
            ["blur", false],
            ["focusout", true],
          ]) {
            try {
              const bEvt =
                typeof FocusEvent === "function"
                  ? new FocusEvent(bName, { bubbles: bBubbles, composed: true })
                  : typeof Event === "function"
                  ? new Event(bName, { bubbles: bBubbles, composed: true })
                  : { type: bName, bubbles: bBubbles, composed: true };
              el.dispatchEvent(bEvt);
            } catch (_e) {}
          }
        }
      }
      outcomes[refId] = outcome;
      continue;
    }

    // Fill Path D: Custom ARIA checkbox / radio / switch
    if (roleAttr === "checkbox" || roleAttr === "radio" || roleAttr === "switch") {
      const targetBool = parseBoolValue(rawValue);
      if (targetBool === null) {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: `Expected boolean value for ARIA ${roleAttr}, got '${String(rawValue)}'.`,
        };
        continue;
      }
      const currBool = el.getAttribute("aria-checked") === "true" || Boolean(el.checked);
      if (currBool !== targetBool) {
        if (typeof el.click === "function") {
          el.click();
        }
        const afterClickBool = el.getAttribute("aria-checked") === "true" || Boolean(el.checked);
        if (afterClickBool !== targetBool) {
          if (typeof el.setAttribute === "function") {
            el.setAttribute("aria-checked", targetBool ? "true" : "false");
          }
          if ("checked" in el) {
            try {
              el.checked = targetBool;
            } catch (_e) {}
          }
        }
        dispatchInputAndChange(el);
        for (const h of shadowHosts) {
          syncShadowHostToggleState(h, targetBool);
        }
      }
      highlightControlAndHost(el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: targetBool,
      };
      continue;
    }

    // Fill Path E: Rich contenteditable surface (single-ownership paste / spied execCommand pipeline).
    // Prevents 2-3x duplication on Lexical (Instagram/Reddit), Slate, ProseMirror, and Draft.js by never cascading
    // into synthetic `beforeinput` + `el.textContent =` + `input` once an editor consumes `paste` or prevents `beforeinput`.
    const ceAttr = el.getAttribute ? el.getAttribute("contenteditable") : null;
    if (ceAttr === "true" || ceAttr === "" || ceAttr === "plaintext-only") {
      const strVal = String(rawValue ?? "");
      const ceInputType = strVal === "" ? "deleteContentBackward" : "insertText";
      const eventData = strVal === "" ? null : strVal;
      // Phase 1: Focus first so editor frameworks attach active state and emit `blur` when switching SPA threads;
      // if focus didn't take (e.g. backgrounded tab), emit a composed `focusin` so focus listeners still fire.
      if (typeof el.focus === "function") {
        try {
          el.focus();
        } catch (_e) {}
      }
      if (getActiveElementInRoot(el) !== el && typeof el.dispatchEvent === "function") {
        try {
          const focusEvt =
            typeof FocusEvent === "function"
              ? new FocusEvent("focusin", { bubbles: true, composed: true })
              : typeof Event === "function"
              ? new Event("focusin", { bubbles: true, composed: true })
              : { type: "focusin", bubbles: true, composed: true };
          el.dispatchEvent(focusEvt);
        } catch (_e) {}
      }

      const isRich = isManagedRichEditor(el);
      const hasNewlines = strVal.includes("\n") || strVal.includes("\r");
      const preferPaste = strVal !== "" && (isRich || (hasNewlines && ceAttr !== "plaintext-only"));
      const canPaste =
        typeof DataTransfer === "function" &&
        typeof ClipboardEvent === "function" &&
        typeof el.dispatchEvent === "function";
      const canExec =
        typeof document !== "undefined" &&
        typeof document.execCommand === "function" &&
        typeof document.createRange === "function" &&
        typeof window !== "undefined" &&
        typeof window.getSelection === "function";

      let fillMethod = "";
      let handled = false;
      let triedPaste = false;

      // Phase 2a: For known controlled rich editors or multiline rich surfaces, try atomic plain-text `paste` first
      // so `\n`/`\n\n` become real paragraph/line-break nodes without touching `el.textContent` or firing `execCommand`.
      if (preferPaste && canPaste) {
        selectEditableContents(el, true);
        triedPaste = true;
        const pasteRes = dispatchPlainTextPaste(el, strVal);
        if (pasteRes.consumed) {
          fillMethod = "paste_event";
          handled = true;
        }
      }

      // Phase 2b: Native Range/Selection + `execCommand` pipeline with capture-phase `beforeinput`/`input` spies
      // (never sends Enter / auto-submits). If a controlled editor calls `preventDefault()` on `beforeinput`
      // or already emits `input`, stop immediately rather than cascading into duplicate fallback insertions.
      if (!handled && canExec) {
        selectEditableContents(el, isRich || triedPaste);
        if (strVal === "") {
          if (editableMatchesValue(el, "")) {
            fillMethod = "execCommand";
            handled = true;
            dispatchPostEditableEvents(el, ceInputType, eventData, true);
          } else {
            const delRes = execCommandWithSpies(el, "delete", null);
            if (delRes.beforeInputPrevented) {
              fillMethod = "execCommand_intercepted";
              handled = true;
            } else if (editableMatchesValue(el, "")) {
              fillMethod = "execCommand";
              handled = true;
              dispatchPostEditableEvents(el, ceInputType, eventData, !delRes.sawInput);
            } else if (delRes.sawInput) {
              fillMethod = "execCommand_intercepted";
              handled = true;
            }
          }
        } else {
          const insRes = execCommandWithSpies(el, "insertText", strVal);
          if (insRes.beforeInputPrevented) {
            fillMethod = "execCommand_intercepted";
            handled = true;
          } else if (insRes.execOk && editableMatchesValue(el, strVal)) {
            fillMethod = "execCommand";
            handled = true;
            dispatchPostEditableEvents(el, ceInputType, eventData, !insRes.sawInput);
          } else if (insRes.sawInput) {
            fillMethod = "execCommand_intercepted";
            handled = true;
          }
        }
      }

      // Phase 2c: If `execCommand` was absent or failed silently without interception, try plain-text `paste` once.
      if (!handled && strVal !== "" && !triedPaste && canPaste) {
        selectEditableContents(el, isRich);
        const pasteRes = dispatchPlainTextPaste(el, strVal);
        if (pasteRes.consumed) {
          fillMethod = "paste_event";
          handled = true;
        }
      }

      // Phase 3: Last-resort fallback (only when neither `paste` nor `execCommand` claimed or handled the edit).
      // Still honors `beforeinput.preventDefault()` so an intercepting editor never gets clobbered by `el.textContent`.
      if (!handled) {
        fillMethod = "input_event_fallback";
        const biRes = dispatchContentEditableInputEvent(el, "beforeinput", ceInputType, eventData);
        if (!biRes.canceled) {
          el.textContent = strVal;
          dispatchPostEditableEvents(el, ceInputType, eventData, true);
        }
      }

      highlightControlAndHost(el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: strVal,
        fill_method: fillMethod,
      };
      continue;
    }

    // Fill Path F: Custom non-input ARIA combobox / listbox when controlled options are open in DOM
    if (roleAttr === "combobox" || hasPopup === "listbox") {
      const desired = String(rawValue ?? "").trim().toLowerCase();
      const controlledId = (el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "").trim();
      let selectedOpt = null;
      if (controlledId) {
        const firstId = controlledId.split(/\s+/)[0];
        let listboxEl = null;
        try {
          const elRoot = typeof el.getRootNode === "function" ? el.getRootNode() : null;
          if (elRoot && typeof elRoot.getElementById === "function") {
            listboxEl = elRoot.getElementById(firstId);
          } else if (elRoot && typeof elRoot.querySelector === "function") {
            listboxEl = elRoot.querySelector(`[id="${firstId}"]`);
          }
          if (!listboxEl) {
            listboxEl =
              typeof document.getElementById === "function"
                ? document.getElementById(firstId)
                : document.querySelector(`[id="${firstId}"]`);
          }
        } catch (_e) {}
        if (listboxEl) {
          const optNodes = querySelectorAllDeep('[role="option"]', listboxEl);
          selectedOpt =
            optNodes.find((o) => (o.textContent || "").replace(/\s+/g, " ").trim().toLowerCase() === desired) ||
            optNodes.find(
              (o) => desired && (o.textContent || "").replace(/\s+/g, " ").trim().toLowerCase().includes(desired)
            ) ||
            null;
        }
      }
      if (selectedOpt && typeof selectedOpt.click === "function") {
        selectedOpt.click();
        highlightControlAndHost(el, shadowHosts);
        outcomes[refId] = {
          ref: refId,
          status: "filled",
          tag,
          label,
          new_value: (selectedOpt.textContent || "").replace(/\s+/g, " ").trim(),
        };
      } else {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: "Custom ARIA dropdown is closed or has no clickable matching option; select this field manually in Chrome.",
        };
      }
      continue;
    }

    outcomes[refId] = {
      ref: refId,
      status: "skipped",
      tag,
      label,
      reason: `Unsupported form element <${tag.toLowerCase()}>.`,
    };
  }

  // ── Allowlisted Local File Attachment (`options.files` via `File` + `DataTransfer`) ──
  // Decodes pre-validated base64 bytes delivered from Python (`browser_bridge.resolve_and_encode_browser_upload_files`)
  // into browser `File` objects and attaches them via `DataTransfer` (or dispatches a fallback `drop` event).
  if (hasFiles) {
    const decodeBase64ToBytes = (b64Str) => {
      const clean = String(b64Str || "").trim();
      if (typeof atob === "function") {
        const binary = atob(clean);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) {
          bytes[i] = binary.charCodeAt(i);
        }
        return bytes;
      }
      if (typeof Buffer !== "undefined" && typeof Buffer.from === "function") {
        return new Uint8Array(Buffer.from(clean, "base64"));
      }
      throw new Error("No base64 decoder available in execution context.");
    };

    const resolveTargetFileInput = (el) => {
      if (!el) return null;
      const eTag = (el.tagName || "").toUpperCase();
      const eType = eTag === "INPUT" ? ((el.getAttribute && el.getAttribute("type")) || el.type || "").toLowerCase() : "";
      // 1. Direct `<input type="file">`
      if (eTag === "INPUT" && eType === "file") return el;
      // 2. `<label for="...">` or wrapping `<label>` pointing to a file input
      if (eTag === "LABEL") {
        if (el.control && (el.control.tagName || "").toUpperCase() === "INPUT") {
          const ct = ((el.control.getAttribute && el.control.getAttribute("type")) || el.control.type || "").toLowerCase();
          if (ct === "file") return el.control;
        }
        const forId = (el.getAttribute && el.getAttribute("for")) || "";
        if (forId) {
          try {
            const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
            const byId =
              (root && typeof root.getElementById === "function" && root.getElementById(forId)) ||
              (typeof document.getElementById === "function" && document.getElementById(forId));
            if (byId && (byId.tagName || "").toUpperCase() === "INPUT") {
              const bt = ((byId.getAttribute && byId.getAttribute("type")) || byId.type || "").toLowerCase();
              if (bt === "file") return byId;
            }
          } catch (_e) {}
        }
      }
      // 3. Single descendant `input[type="file"]` inside `el`
      const desc = querySelectorAllDeep('input[type="file"]', el);
      if (desc.length === 1) return desc[0];
      // 4. Single `input[type="file"]` inside a compact ancestor dropzone/browse wrapper (depth <= 3)
      let curr = el.parentElement;
      for (let depth = 0; curr && depth < 3; depth += 1) {
        const cTag = (curr.tagName || "").toUpperCase();
        if (cTag === "BODY" || cTag === "HTML" || cTag === "MAIN") break;
        const nearby = querySelectorAllDeep('input[type="file"]', curr);
        if (nearby.length === 1) return nearby[0];
        if (nearby.length > 1) break;
        curr = curr.parentElement;
      }
      return null;
    };

    const isAcceptCompatible = (acceptAttr, filename) => {
      const cleanAcc = String(acceptAttr || "").trim().toLowerCase();
      if (!cleanAcc) return true;
      const lowerName = String(filename || "").toLowerCase();
      const dotIdx = lowerName.lastIndexOf(".");
      const ext = dotIdx >= 0 ? lowerName.slice(dotIdx) : "";
      for (const rawTok of cleanAcc.split(",")) {
        const tok = rawTok.trim();
        if (!tok || tok === "*/*") return true;
        if (tok.startsWith(".") && ext === tok) return true;
        if (tok === "application/pdf" && ext === ".pdf") return true;
        if (tok.startsWith("image/") && [".png", ".jpg", ".jpeg", ".webp", ".gif"].includes(ext)) return true;
        if (tok.includes("word") && [".doc", ".docx"].includes(ext)) return true;
      }
      return false;
    };

    for (const [refId, fileSpec] of Object.entries(filesMap)) {
      const el = refElements.get(refId);
      const staleOutcome = evaluateStaleRef(refId, el);
      if (staleOutcome) {
        outcomes[refId] = staleOutcome;
        continue;
      }
      if (!el) continue;

      const label = resolveFieldLabel(el);
      const tag = (el.tagName || "").toUpperCase();
      if (!fileSpec || typeof fileSpec !== "object" || !fileSpec.filename || !fileSpec.data_base64) {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: "Invalid file payload (missing filename or base64 data).",
        };
        continue;
      }

      const filename = String(fileSpec.filename);
      const mimeType = String(fileSpec.mime_type || "application/octet-stream");
      const sizeBytes = Number(fileSpec.size_bytes || 0);
      const targetInput = resolveTargetFileInput(el);
      const disabledCheck = targetInput || el;
      if (
        Boolean(disabledCheck.disabled) ||
        (disabledCheck.hasAttribute && disabledCheck.hasAttribute("disabled")) ||
        (disabledCheck.getAttribute && disabledCheck.getAttribute("aria-disabled") === "true")
      ) {
        outcomes[refId] = {
          ref: refId,
          status: "blocked",
          tag: targetInput ? "INPUT" : tag,
          label: resolveFieldLabel(disabledCheck) || label,
          reason: "Target file upload control is disabled.",
        };
        continue;
      }

      try {
        const byteArray = decodeBase64ToBytes(fileSpec.data_base64);
        const finalSize = sizeBytes > 0 ? sizeBytes : byteArray.byteLength;
        // Construct a real browser `File` and `DataTransfer` container (mock-compatible fallback in Node tests)
        const fileObj =
          typeof File === "function"
            ? new File([byteArray], filename, { type: mimeType })
            : { name: filename, type: mimeType, size: finalSize };
        const dt =
          typeof DataTransfer === "function"
            ? new DataTransfer()
            : {
                files: [fileObj],
                items: { add: () => {} },
              };
        if (dt.items && typeof dt.items.add === "function") {
          dt.items.add(fileObj);
        }

        if (targetInput) {
          const acceptAttr = (targetInput.getAttribute && targetInput.getAttribute("accept")) || "";
          const acceptWarn =
            acceptAttr && !isAcceptCompatible(acceptAttr, filename)
              ? `Filename '${filename}' may not match accept='${acceptAttr}'.`
              : "";
          // Assign `dt.files` directly; fall back to `Object.defineProperty` if host mocks expose read-only `.files`
          try {
            targetInput.files = dt.files;
          } catch (_assignErr) {
            Object.defineProperty(targetInput, "files", {
              value: dt.files,
              configurable: true,
              writable: true,
            });
          }
          dispatchInputAndChange(targetInput);
          const visibleAnchor =
            el !== targetInput ? el : targetInput.parentElement || targetInput;
          highlightControlAndHost(visibleAnchor, getSingleControlShadowHosts(targetInput));
          outcomes[refId] = {
            ref: refId,
            status: "filled",
            tag: "INPUT",
            label: resolveFieldLabel(targetInput) || label,
            new_value: `${filename} (${finalSize} B)`,
            filename,
            size_bytes: finalSize,
            fill_method: "file_datatransfer",
            ...(acceptWarn ? { note: acceptWarn } : {}),
          };
        } else {
          // Fallback for JS-only dropzones without a reachable `<input type="file">`: emit drag/drop events
          const roleAttr = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
          const elCls = (el.className || "").toString().toLowerCase();
          const isDropLike =
            tag === "BUTTON" ||
            roleAttr === "button" ||
            /drop|upload|browse|file/.test(`${label.toLowerCase()} ${elCls}`);
          if (!isDropLike) {
            outcomes[refId] = {
              ref: refId,
              status: "skipped",
              tag,
              label,
              reason: "No reachable <input type='file'> or upload dropzone associated with this ref.",
            };
            continue;
          }
          for (const evtName of ["dragenter", "dragover", "drop"]) {
            try {
              const evt =
                typeof DragEvent === "function"
                  ? new DragEvent(evtName, { bubbles: true, cancelable: true, composed: true, dataTransfer: dt })
                  : typeof Event === "function"
                  ? Object.assign(new Event(evtName, { bubbles: true, cancelable: true, composed: true }), {
                      dataTransfer: dt,
                    })
                  : { type: evtName, bubbles: true, cancelable: true, composed: true, dataTransfer: dt };
              el.dispatchEvent(evt);
            } catch (_e) {}
          }
          highlightFilledElement(el);
          outcomes[refId] = {
            ref: refId,
            status: "filled",
            tag,
            label,
            new_value: `${filename} (${finalSize} B)`,
            filename,
            size_bytes: finalSize,
            fill_method: "dropzone_dragevent",
          };
        }
      } catch (fileErr) {
        outcomes[refId] = {
          ref: refId,
          status: "skipped",
          tag,
          label,
          reason: `File attachment failed: ${fileErr && fileErr.message ? fileErr.message : String(fileErr)}`,
        };
      }
    }
  }

  return outcomes;
}

/**
 * Self-contained second-phase deferred `Enter` dispatcher injected after a short macrotask
 * (`~65ms`) so React 18 / Vue / Next.js controlled inputs commit `.value` before `keydown("Enter")`.
 *
 * @param {string[]} refIds - Transient `data-nexus-ref` handles approved by `fillFormFieldsInFrame`.
 * @returns {Object<string, { triggered: boolean, trigger_method?: string, autocomplete_open?: boolean, reason?: string }>}
 */
function triggerDeferredSearchEnterInFrame(refIds) {
  const results = {};
  if (!Array.isArray(refIds) || refIds.length === 0) {
    return results;
  }

  // Inline composed-tree query so Chrome `executeScript` serialization stays 100% self-contained
  const getOpenOrClosedShadowRoot = (node) => {
    if (!node) return null;
    if (node.shadowRoot) return node.shadowRoot;
    try {
      if (typeof chrome !== "undefined" && chrome.dom && typeof chrome.dom.openOrClosedShadowRoot === "function") {
        return chrome.dom.openOrClosedShadowRoot(node) || null;
      }
    } catch (_e) {}
    return null;
  };
  const querySelectorAllDeep = (selector, rootNode = document) => {
    const out = [];
    const seen = new Set();
    const visitScope = (scope) => {
      if (!scope) return;
      const hasQsa = typeof scope.querySelectorAll === "function";
      if (hasQsa) {
        try {
          for (const match of scope.querySelectorAll(selector)) {
            if (match && !seen.has(match)) {
              seen.add(match);
              out.push(match);
            }
          }
        } catch (_e) {}
      }
      const walkChildren = (node) => {
        if (!node) return;
        if (!hasQsa && node !== scope && typeof node.matches === "function") {
          try {
            if (node.matches(selector) && !seen.has(node)) {
              seen.add(node);
              out.push(node);
            }
          } catch (_e) {}
        }
        const sr = getOpenOrClosedShadowRoot(node);
        if (sr) visitScope(sr);
        const kids = node.children || node.childNodes;
        if (kids && kids.length > 0) {
          for (const child of kids) {
            if (child && child.nodeType === 1) walkChildren(child);
          }
        } else if (node === document) {
          if (document.documentElement) walkChildren(document.documentElement);
          else if (document.body) walkChildren(document.body);
        }
      };
      walkChildren(scope);
    };
    visitScope(rootNode);
    return out;
  };

  const isVisibleNode = (node) => {
    if (!node) return false;
    const tag = (node.tagName || "").toUpperCase();
    if (tag === "HTML" || tag === "BODY") return true;
    if (node.hasAttribute && (node.hasAttribute("hidden") || node.getAttribute("aria-hidden") === "true")) {
      return false;
    }
    try {
      if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
        const st = window.getComputedStyle(node);
        if (st && (st.display === "none" || st.visibility === "hidden")) return false;
      }
    } catch (_e) {}
    return true;
  };

  const refElements = new Map();
  for (const node of querySelectorAllDeep("[data-nexus-ref]", document)) {
    const refAttr = node && typeof node.getAttribute === "function" ? node.getAttribute("data-nexus-ref") : null;
    if (refAttr) refElements.set(refAttr, node);
  }

  for (const refId of refIds) {
    const el = refElements.get(refId);
    if (!el) {
      results[refId] = { triggered: false, reason: "Element ref unmounted before deferred Enter dispatch." };
      continue;
    }
    const tag = (el.tagName || "").toUpperCase();
    if (
      tag !== "INPUT" ||
      Boolean(el.disabled) ||
      Boolean(el.readOnly) ||
      (el.hasAttribute && (el.hasAttribute("disabled") || el.hasAttribute("readonly"))) ||
      (el.getAttribute && el.getAttribute("aria-disabled") === "true")
    ) {
      results[refId] = { triggered: false, reason: "Input became disabled, read-only, or ineligible." };
      continue;
    }

    const inputType = (el.getAttribute("type") || el.type || "text").toLowerCase();
    if (typeof el.dispatchEvent === "function") {
      for (const evtName of ["keydown", "keypress", "keyup"]) {
        const init = {
          key: "Enter",
          code: "Enter",
          keyCode: 13,
          which: 13,
          bubbles: true,
          cancelable: true,
          composed: true,
        };
        try {
          const evt =
            typeof KeyboardEvent === "function"
              ? new KeyboardEvent(evtName, init)
              : typeof Event === "function"
              ? Object.assign(new Event(evtName, { bubbles: true, cancelable: true, composed: true }), {
                  key: "Enter",
                  code: "Enter",
                  keyCode: 13,
                  which: 13,
                })
              : { type: evtName, ...init };
          el.dispatchEvent(evt);
        } catch (_e) {}
      }
      if (inputType === "search") {
        try {
          const sEvt =
            typeof Event === "function"
              ? new Event("search", { bubbles: true, composed: true })
              : { type: "search", bubbles: true, composed: true };
          el.dispatchEvent(sEvt);
        } catch (_e) {}
      }
    }

    let autocompleteOpen = Boolean(el.getAttribute && el.getAttribute("aria-expanded") === "true");
    if (!autocompleteOpen && el.getAttribute) {
      const controlledId = (el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "").trim();
      if (controlledId) {
        const firstId = controlledId.split(/\s+/)[0];
        let popupEl = null;
        try {
          const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
          if (root && typeof root.getElementById === "function") popupEl = root.getElementById(firstId);
          if (!popupEl && typeof document.getElementById === "function") popupEl = document.getElementById(firstId);
          if (!popupEl && typeof document.querySelector === "function") {
            const safeId =
              typeof CSS !== "undefined" && typeof CSS.escape === "function"
                ? CSS.escape(firstId)
                : firstId.replace(/["\\]/g, "");
            popupEl = document.querySelector(`[id="${safeId}"]`);
          }
        } catch (_e) {}
        if (popupEl && isVisibleNode(popupEl)) {
          const opts = querySelectorAllDeep('[role="option"], button', popupEl);
          if (opts.some((o) => isVisibleNode(o))) {
            autocompleteOpen = true;
          }
        }
      }
    }

    results[refId] = {
      triggered: true,
      trigger_method: "deferred_enter_event",
      autocomplete_open: autocompleteOpen,
    };
  }

  return results;
}

/**
 * Self-contained page MAIN-world sync pass resetting React's `_valueTracker` expando and
 * dispatching `input`/`change` (+ optional `blur`/`focusout`) on `[data-nexus-ref]` text controls.
 *
 * Why needed: Chrome's isolated content-script world cannot read or mutate expando properties
 * such as `el._valueTracker` attached by React in the page's MAIN world. Running this tiny
 * self-contained function with `world: "MAIN"` ensures controlled inline editors (e.g. Handshake
 * Projects auto-save cards) detect the dirty value delta on blur/change.
 *
 * @param {Array<{ref: string, prev_value: string, new_value: string, should_blur?: boolean}>} entries
 */
function syncFilledTextControlsInMainWorld(entries) {
  const list = Array.isArray(entries) ? entries : [];
  if (list.length === 0) return { synced: 0 };

  const getOpenRoot = (node) => {
    if (!node) return null;
    try {
      if (typeof chrome !== "undefined" && chrome && chrome.dom && typeof chrome.dom.openOrClosedShadowRoot === "function") {
        const sr = chrome.dom.openOrClosedShadowRoot(node);
        if (sr) return sr;
      }
    } catch (_e) {}
    return node.shadowRoot || null;
  };

  const findByRef = (refId) => {
    const safeRef = String(refId || "").replace(/["\\]/g, "");
    if (!safeRef) return null;
    const sel = `[data-nexus-ref="${safeRef}"]`;
    const stack = [document];
    const seen = new Set();
    while (stack.length > 0) {
      const root = stack.pop();
      if (!root || seen.has(root)) continue;
      seen.add(root);
      if (typeof root.querySelector === "function") {
        try {
          const hit = root.querySelector(sel);
          if (hit) return hit;
        } catch (_e) {}
      }
      if (typeof root.querySelectorAll === "function") {
        try {
          const all = root.querySelectorAll("*");
          for (let i = 0; i < all.length; i += 1) {
            const sr = getOpenRoot(all[i]);
            if (sr && !seen.has(sr)) stack.push(sr);
          }
        } catch (_e) {}
      } else if (root.childNodes && root.childNodes.length > 0) {
        for (let i = 0; i < root.childNodes.length; i += 1) {
          const child = root.childNodes[i];
          const sr = getOpenRoot(child);
          if (sr && !seen.has(sr)) stack.push(sr);
          if (child && child.childNodes && child.childNodes.length > 0) stack.push(child);
        }
      }
    }
    return null;
  };

  let synced = 0;
  for (let i = 0; i < list.length; i += 1) {
    const item = list[i];
    if (!item || !item.ref) continue;
    const el = findByRef(item.ref);
    if (!el) continue;
    const tag = String(el.tagName || "").toUpperCase();
    if (tag !== "INPUT" && tag !== "TEXTAREA") continue;

    const prevVal = String(item.prev_value ?? "");
    const nextVal = String(item.new_value ?? "");
    try {
      const proto =
        tag === "TEXTAREA"
          ? typeof HTMLTextAreaElement !== "undefined"
            ? HTMLTextAreaElement.prototype
            : null
          : typeof HTMLInputElement !== "undefined"
          ? HTMLInputElement.prototype
          : null;
      const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
      if (desc && typeof desc.set === "function") {
        desc.set.call(el, nextVal);
      } else {
        el.value = nextVal;
      }
    } catch (_e) {
      el.value = nextVal;
    }

    if (el._valueTracker && typeof el._valueTracker.setValue === "function") {
      try {
        el._valueTracker.setValue(prevVal);
      } catch (_e) {}
    }

    if (typeof el.dispatchEvent === "function") {
      try {
        const inputEvt =
          typeof InputEvent === "function"
            ? new InputEvent("input", { bubbles: true, composed: true, data: nextVal, inputType: "insertText" })
            : typeof Event === "function"
            ? new Event("input", { bubbles: true, composed: true })
            : { type: "input", bubbles: true, composed: true };
        el.dispatchEvent(inputEvt);
      } catch (_e) {}
      try {
        const changeEvt =
          typeof Event === "function"
            ? new Event("change", { bubbles: true, composed: true })
            : { type: "change", bubbles: true, composed: true };
        el.dispatchEvent(changeEvt);
      } catch (_e) {}
    }

    if (item.should_blur === true) {
      if (typeof el.blur === "function") {
        try {
          el.blur();
        } catch (_e) {}
      }
      if (typeof el.dispatchEvent === "function") {
        for (const [bName, bBubbles] of [
          ["blur", false],
          ["focusout", true],
        ]) {
          try {
            const bEvt =
              typeof FocusEvent === "function"
                ? new FocusEvent(bName, { bubbles: bBubbles, composed: true })
                : typeof Event === "function"
                ? new Event(bName, { bubbles: bBubbles, composed: true })
                : { type: bName, bubbles: bBubbles, composed: true };
            el.dispatchEvent(bEvt);
          } catch (_e) {}
        }
      }
    }
    synced += 1;
  }

  return { synced };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    fillFormFieldsInFrame,
    triggerDeferredSearchEnterInFrame,
    syncFilledTextControlsInMainWorld,
  };
}
