/**
 * tab_actions.js — Self-contained in-page action helpers for Nexus Browser Bridge.
 *
 * Loaded into the MV3 service worker via `importScripts("tab_actions.js")` in `background.js`
 * (and `require("./tab_actions.js")` in Node.js DOM tests). Every exported function is passed to
 * `chrome.scripting.executeScript({ func: ... })` and MUST stay 100% self-contained.
 */

/**
 * Probes whether a tab's DOM (and Angular/SPA content on Google Messages) has hydrated.
 */
function checkSpaDomReadyInFrame() {
  const readyState = document.readyState || "";
  if (readyState !== "complete" && readyState !== "interactive") {
    return { ready: false, reason: "document_loading" };
  }
  const href = (window.location && window.location.href) || "";
  if (/messages\.google\.com\/web/i.test(href)) {
    const hasMessagesUi = Boolean(
      document.querySelector(
        "mws-conversation-list-item, mws-message-wrapper, [data-e2e-message-wrapper], qr-code, mws-pairing-page"
      )
    );
    return { ready: hasMessagesUi, reason: hasMessagesUi ? "messages_hydrated" : "messages_hydrating" };
  }
  const bodyLen = document.body ? (document.body.innerText || document.body.textContent || "").trim().length : 0;
  return { ready: bodyLen > 20 || readyState === "complete", reason: "dom_ready" };
}

/**
 * Executes a guarded non-submit (or safe read-only `<form method="get">` filter submit) click
 * on a transient `[data-nexus-ref]` element inside a frame.
 * Hard-blocks `POST`/un-methoded form submissions, message sends (`Send`), checkouts, and destructive delete controls.
 *
 * @param {string} refId - Transient `data-nexus-ref` handle stamped by `extractTabMarkdownReadOnly`
 */
function clickElementByRefInFrame(refId) {
  // Recursively traverses `rootNode` and nested open `shadowRoot` trees so Shadow DOM refs resolve cleanly.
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
        if (node.shadowRoot) {
          visitScope(node.shadowRoot);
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

  const isSingleControlShadowHost = (host) => {
    if (!host || !host.shadowRoot) return false;
    return querySelectorAllDeep(CONTROL_SELECTOR, host.shadowRoot).length <= 1;
  };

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

  // Dispatches `bubbles: true, composed: true` events so light-DOM Katana/Polaris/Lit listeners react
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

  const safeRef =
    typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(String(refId || ""))
      : String(refId || "").replace(/["\\]/g, "");
  const target = querySelectorAllDeep(`[data-nexus-ref="${safeRef}"]`, document)[0] || null;
  if (!target) {
    return { found: false, ref: refId, status: "not_found" };
  }

  const tag = (target.tagName || "").toUpperCase();
  const shadowHosts = getSingleControlShadowHosts(target);
  const explicitType = ((target.getAttribute && target.getAttribute("type")) || "").trim().toLowerCase();
  const propType = (target.type || "").toLowerCase();
  const hasFormOwner = Boolean(
    target.form ||
      (target.getAttribute && target.getAttribute("form")) ||
      (target.closest && target.closest("form"))
  );
  const label = (
    target.textContent ||
    (target.getAttribute && (target.getAttribute("aria-label") || target.getAttribute("title"))) ||
    resolveAriaLabelledBy(target) ||
    resolveShadowHostLabel(target) ||
    target.value ||
    ""
  )
    .replace(/\s+/g, " ")
    .trim();

  const BLOCKED_CLICK_RE =
    /\b(send|submit|book appointment|apply now|complete application|place order|checkout|pay|purchase|buy now|delete|remove|trash|unsubscribe|confirm|sign out|log out)\b/i;
  const SENSITIVE_FORM_FIELD_RE =
    /(?:\bcc[-_]|credit[-_ ]?card|card[-_ ]?number|\bcv[cv]\b|\bcsc\b|security[-_ ]?code|\bssn\b|social[-_ ]?security|password|routing[-_ ]?number|bank[-_ ]?account|iban)/i;

  // Resolves the owning <form> via DOM `.form`, explicit `form="<id>"` attribute, or nearest ancestor <form>
  const resolveOwnerForm = (el) => {
    if (!el) return null;
    if (el.form) return el.form;
    const formAttr = el.getAttribute && el.getAttribute("form");
    if (typeof formAttr === "string" && formAttr.trim()) {
      const cleanFormId = formAttr.trim();
      try {
        if (typeof document.getElementById === "function") {
          const byId = document.getElementById(cleanFormId);
          if (byId) return byId;
        }
        if (typeof document.querySelector === "function") {
          const safeId =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(cleanFormId)
              : cleanFormId.replace(/["\\]/g, "");
          const bySel = document.querySelector(`form[id="${safeId}"]`);
          if (bySel) return bySel;
        }
      } catch (_e) {}
      return null;
    }
    return el.closest ? el.closest("form") : null;
  };

  // Permits idempotent search/filter submits ONLY inside an explicit `<form method="get">` with no sensitive fields
  const isSafeReadOnlyGetSubmit = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    const elTag = (el.tagName || "").toUpperCase();
    if (elTag !== "INPUT" && elTag !== "BUTTON") return false;

    const exType = ((el.getAttribute && el.getAttribute("type")) || "").trim().toLowerCase();
    const prType = (el.type || exType || "").toLowerCase();
    if (exType === "reset" || prType === "reset" || exType === "image" || prType === "image") {
      return false;
    }
    if (exType !== "submit" && prType !== "submit") return false;

    const formEl = resolveOwnerForm(el);
    if (!formEl) return false;

    const btnFormMethod = ((el.getAttribute && el.getAttribute("formmethod")) || "").trim().toLowerCase();
    const formMethod = ((formEl.getAttribute && formEl.getAttribute("method")) || "").trim().toLowerCase();
    const isExplicitGet = btnFormMethod ? btnFormMethod === "get" : formMethod === "get";
    if (!isExplicitGet) return false;

    const rawAction =
      ((el.getAttribute && el.getAttribute("formaction")) || (formEl.getAttribute && formEl.getAttribute("action")) || "")
        .trim()
        .toLowerCase();
    if (rawAction.startsWith("javascript:")) return false;

    const controls = [];
    const seenControls = new Set();
    if (typeof formEl.querySelectorAll === "function" || formEl.shadowRoot) {
      try {
        for (const c of querySelectorAllDeep("input, textarea, select", formEl)) {
          if (c && !seenControls.has(c)) {
            seenControls.add(c);
            controls.push(c);
          }
        }
      } catch (_e) {}
    }
    if (formEl.elements && typeof formEl.elements.length === "number") {
      for (let i = 0; i < formEl.elements.length; i += 1) {
        const c = formEl.elements[i];
        if (c && !seenControls.has(c)) {
          seenControls.add(c);
          controls.push(c);
        }
      }
    }

    for (const ctrl of controls) {
      const cTag = (ctrl.tagName || "").toUpperCase();
      const cType = ((ctrl.getAttribute && ctrl.getAttribute("type")) || ctrl.type || "").trim().toLowerCase();
      if (cTag === "INPUT" && (cType === "password" || cType === "file")) {
        return false;
      }
      const cHosts = getSingleControlShadowHosts(ctrl);
      const ctrlHaystack = [
        ctrl.getAttribute && ctrl.getAttribute("autocomplete"),
        ctrl.getAttribute && ctrl.getAttribute("name"),
        ctrl.id,
        ctrl.getAttribute && ctrl.getAttribute("aria-label"),
        ctrl.getAttribute && ctrl.getAttribute("placeholder"),
        ...cHosts.flatMap((h) => [
          h.getAttribute && h.getAttribute("autocomplete"),
          h.getAttribute && h.getAttribute("name"),
          h.id,
          h.getAttribute && h.getAttribute("label"),
          h.getAttribute && h.getAttribute("aria-label"),
        ]),
      ]
        .filter(Boolean)
        .join(" ");
      if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) {
        return false;
      }
    }

    return true;
  };

  const attrBundle = [
    target.className ? target.className.toString() : "",
    target.id || "",
    (target.getAttribute && target.getAttribute("name")) || "",
    (target.getAttribute && target.getAttribute("data-testid")) || "",
    (target.getAttribute && target.getAttribute("data-e2e")) || "",
  ]
    .join(" ")
    .toLowerCase();

  const isSubmitControl =
    explicitType === "submit" ||
    (tag === "INPUT" && propType === "submit") ||
    (tag === "BUTTON" && !explicitType && propType === "submit" && hasFormOwner);

  const isSubmitOrDestructive =
    explicitType === "reset" ||
    propType === "reset" ||
    (isSubmitControl && !isSafeReadOnlyGetSubmit(target)) ||
    (target.hasAttribute && target.hasAttribute("data-e2e-send-text-button")) ||
    attrBundle.includes("send-button") ||
    attrBundle.includes("send_button") ||
    Boolean(label && BLOCKED_CLICK_RE.test(label));

  if (isSubmitOrDestructive) {
    return {
      found: true,
      ref: refId,
      status: "blocked",
      tag: tag.toLowerCase(),
      label: label.slice(0, 80),
      reason: "Blocked submit, send, checkout, or destructive control (assisted-draft safety invariant).",
    };
  }

  const isHostDisabled = shadowHosts.some((h) =>
    Boolean(
      Boolean(h.disabled) ||
        (h.hasAttribute && h.hasAttribute("disabled")) ||
        (h.getAttribute && h.getAttribute("aria-disabled") === "true")
    )
  );
  if (
    isHostDisabled ||
    target.disabled ||
    (target.hasAttribute && target.hasAttribute("disabled")) ||
    (target.getAttribute && target.getAttribute("aria-disabled") === "true")
  ) {
    return {
      found: true,
      ref: refId,
      status: "blocked",
      tag: tag.toLowerCase(),
      label: label.slice(0, 80),
      reason: "Target control is disabled.",
    };
  }

  const roleAttr = ((target.getAttribute && target.getAttribute("role")) || "").toLowerCase();
  const isToggleControl =
    (tag === "INPUT" &&
      (explicitType === "checkbox" ||
        explicitType === "radio" ||
        propType === "checkbox" ||
        propType === "radio")) ||
    roleAttr === "checkbox" ||
    roleAttr === "radio" ||
    roleAttr === "switch";

  const beforeChecked = isToggleControl
    ? Boolean(target.checked || (target.getAttribute && target.getAttribute("aria-checked") === "true"))
    : null;

  if (typeof target.scrollIntoView === "function") {
    try {
      target.scrollIntoView({ block: "center", behavior: "instant" });
    } catch (_e) {}
  }
  target.click();

  if (isToggleControl) {
    const afterChecked = Boolean(
      target.checked || (target.getAttribute && target.getAttribute("aria-checked") === "true")
    );
    const targetBool = afterChecked !== beforeChecked ? afterChecked : !beforeChecked;

    // Update ARIA toggle attributes manually if custom element click() lacked a built-in handler
    if ((roleAttr === "checkbox" || roleAttr === "radio" || roleAttr === "switch") && afterChecked === beforeChecked) {
      if (typeof target.setAttribute === "function") {
        target.setAttribute("aria-checked", targetBool ? "true" : "false");
      }
      if ("checked" in target) {
        try {
          target.checked = targetBool;
        } catch (_e) {}
      }
    }

    if (shadowHosts.length > 0 || roleAttr === "checkbox" || roleAttr === "radio" || roleAttr === "switch") {
      dispatchInputAndChange(target);
    }
    for (const h of shadowHosts) {
      syncShadowHostToggleState(h, targetBool);
    }
  }
  return {
    found: true,
    ref: refId,
    status: "clicked",
    tag: tag.toLowerCase(),
    label: label.slice(0, 80),
  };
}

/**
 * Scrolls the active SPA container (e.g. Google Messages thread/list) or document viewport.
 * Runs `passes` scroll steps with a settle delay so virtualized message lists mount older/newer nodes.
 */
async function scrollTabViewportInFrame(direction, passes) {
  const dir = String(direction || "down").toLowerCase();
  const stepCount = Math.min(10, Math.max(1, Number(passes) || 1));

  const isAnc = (ancestor, descendant) => {
    if (!ancestor || !descendant) return false;
    let curr = descendant.parentElement;
    while (curr) {
      if (curr === ancestor) return true;
      curr = curr.parentElement;
    }
    return false;
  };

  const sidebarEl = document.querySelector("mws-conversations-list, nav");
  const inSidebar = (el) => Boolean(sidebarEl && el && (el === sidebarEl || isAnc(sidebarEl, el)));

  const findScrollableDescendant = (rootEl) => {
    if (!rootEl) return null;
    const candidates = [rootEl];
    if (typeof rootEl.querySelectorAll === "function") {
      for (const d of rootEl.querySelectorAll("div, ul, section, mws-messages-list")) {
        candidates.push(d);
      }
    }
    let best = null;
    let bestSpan = 0;
    for (const c of candidates) {
      if (
        typeof c.scrollHeight === "number" &&
        typeof c.clientHeight === "number" &&
        c.scrollHeight > c.clientHeight + 20
      ) {
        const span = c.scrollHeight - c.clientHeight;
        if (span > bestSpan) {
          best = c;
          bestSpan = span;
        }
      }
    }
    return best;
  };

  const findMessagingThreadScroller = () => {
    const firstMsg = document.querySelector("mws-message-wrapper, [data-e2e-message-wrapper]");
    let threadPaneRoot = null;
    let fallbackOverflowEl = null;
    let curr = firstMsg ? firstMsg.parentElement : null;
    while (curr && curr !== document.body && curr !== document.documentElement) {
      if (sidebarEl && (curr === sidebarEl || isAnc(curr, sidebarEl))) break;
      threadPaneRoot = curr;
      if (
        typeof curr.scrollHeight === "number" &&
        typeof curr.clientHeight === "number" &&
        curr.clientHeight > 0 &&
        curr.scrollHeight > curr.clientHeight + 10
      ) {
        let overflowY = "";
        try {
          const st = window.getComputedStyle(curr);
          overflowY = (st && st.overflowY) || "";
        } catch (_e) {}
        if (!overflowY || /^(auto|scroll|overlay)$/i.test(overflowY)) {
          return curr;
        }
        if (!fallbackOverflowEl) fallbackOverflowEl = curr;
      }
      curr = curr.parentElement;
    }

    if (threadPaneRoot && typeof threadPaneRoot.querySelectorAll === "function") {
      let best = null;
      let bestSpan = 0;
      let bestAny = null;
      let bestAnySpan = 0;
      for (const el of threadPaneRoot.querySelectorAll("*")) {
        if (inSidebar(el)) continue;
        if (
          typeof el.scrollHeight === "number" &&
          typeof el.clientHeight === "number" &&
          el.clientHeight > 0 &&
          el.scrollHeight > el.clientHeight + 10
        ) {
          const span = el.scrollHeight - el.clientHeight;
          let overflowY = "";
          try {
            const st = window.getComputedStyle(el);
            overflowY = (st && st.overflowY) || "";
          } catch (_e) {}
          if (!overflowY || /^(auto|scroll|overlay)$/i.test(overflowY)) {
            if (span > bestSpan) {
              best = el;
              bestSpan = span;
            }
          } else if (span > bestAnySpan) {
            bestAny = el;
            bestAnySpan = span;
          }
        }
      }
      if (best) return best;
      if (bestAny) return bestAny;
    }
    return fallbackOverflowEl || threadPaneRoot || (firstMsg ? firstMsg.parentElement : null);
  };

  let container = null;
  let containerLabel = "document";
  const hasThread = Boolean(document.querySelector("mws-message-wrapper, [data-e2e-message-wrapper]"));
  const hasSidebar = Boolean(document.querySelector("mws-conversation-list-item"));

  if (hasThread) {
    container = findMessagingThreadScroller();
    containerLabel = "messages-thread";
  } else if (hasSidebar) {
    container = findScrollableDescendant(sidebarEl);
    if (container) containerLabel = "conversations-list";
  }

  // Only scan generic body divs when NOT inside a resolved messaging thread so sidebar scrollers are never touched
  if (!hasThread && !container && document.body && typeof document.body.querySelectorAll === "function") {
    const allDivs = document.body.querySelectorAll("div, section, main, ul");
    let best = null;
    let bestSpan = 0;
    for (const el of allDivs) {
      if (
        typeof el.scrollHeight === "number" &&
        typeof el.clientHeight === "number" &&
        el.scrollHeight > el.clientHeight + 40
      ) {
        try {
          const st = window.getComputedStyle(el);
          if (st && /^(auto|scroll|overlay)$/i.test(st.overflowY || "")) {
            const span = el.scrollHeight - el.clientHeight;
            if (span > bestSpan) {
              best = el;
              bestSpan = span;
            }
          }
        } catch (_e) {}
      }
    }
    if (best) {
      container = best;
      containerLabel = "container";
    }
  }

  if (!container) {
    container = document.scrollingElement || document.documentElement || document.body;
  }

  const sleep = (ms) =>
    typeof setTimeout === "function" ? new Promise((resolve) => setTimeout(resolve, ms)) : Promise.resolve();

  const readScrollState = (el) => {
    const rawTop = Number((el && el.scrollTop) || 0);
    const scrollHeight = Number((el && el.scrollHeight) || 0);
    const clientHeight = Number((el && el.clientHeight) || 0);
    const maxScroll = Math.max(0, scrollHeight - clientHeight);
    let isColumnReverse = rawTop < 0;
    if (!isColumnReverse && rawTop === 0 && maxScroll > 0 && el) {
      try {
        const st = window.getComputedStyle(el);
        if (st && st.flexDirection === "column-reverse") {
          isColumnReverse = true;
        }
      } catch (_e) {}
    }
    const visualTop = isColumnReverse
      ? Math.max(0, Math.min(maxScroll, maxScroll + rawTop))
      : Math.max(0, Math.min(maxScroll, rawTop));
    return { rawTop, scrollHeight, clientHeight, maxScroll, isColumnReverse, visualTop };
  };

  const isDocScroller =
    container === document.scrollingElement || container === document.documentElement || container === document.body;

  for (let idx = 0; idx < stepCount; idx += 1) {
    const prevMsgCount = hasThread
      ? document.querySelectorAll("mws-message-wrapper, [data-e2e-message-wrapper]").length
      : 0;
    const { scrollHeight, clientHeight, maxScroll, isColumnReverse, visualTop } = readScrollState(container);

    let nextVisualTop = visualTop;
    if (dir === "top") {
      nextVisualTop = 0;
    } else if (dir === "bottom") {
      nextVisualTop = maxScroll;
    } else if (dir === "up") {
      const stepPx = Math.max(120, Math.round((clientHeight || 600) * 0.8));
      nextVisualTop = Math.max(0, visualTop - stepPx);
    } else {
      const stepPx = Math.max(120, Math.round((clientHeight || 600) * 0.8));
      nextVisualTop = Math.min(maxScroll, visualTop + stepPx);
    }

    const nextRawTop = isColumnReverse ? nextVisualTop - maxScroll : nextVisualTop;
    container.scrollTop = nextRawTop;
    if (typeof container.scrollTo === "function") {
      try {
        container.scrollTo({ top: nextRawTop, behavior: "instant" });
      } catch (_e) {}
    }
    if (isDocScroller && typeof window.scrollTo === "function") {
      try {
        window.scrollTo(0, nextRawTop);
      } catch (_e) {}
    }
    if (typeof Event === "function" && typeof container.dispatchEvent === "function") {
      try {
        container.dispatchEvent(new Event("scroll", { bubbles: true }));
      } catch (_e) {}
    }

    if (hasThread && (dir === "up" || dir === "top") && nextVisualTop <= 2) {
      let firstItem = null;
      for (const item of document.querySelectorAll("mws-tombstone, mws-message-wrapper, [data-e2e-message-wrapper]")) {
        if (!inSidebar(item)) {
          firstItem = item;
          break;
        }
      }
      if (firstItem && typeof firstItem.scrollIntoView === "function") {
        try {
          firstItem.scrollIntoView({ block: "start", behavior: "instant" });
        } catch (_e) {}
        for (let poll = 0; poll < 4; poll += 1) {
          await sleep(200);
          const nowCount = document.querySelectorAll("mws-message-wrapper, [data-e2e-message-wrapper]").length;
          if (nowCount > prevMsgCount || Number(container.scrollHeight || 0) > scrollHeight) {
            break;
          }
        }
      } else {
        await sleep(50);
      }
    } else if (hasThread && (dir === "bottom" || (dir === "down" && nextVisualTop >= maxScroll - 2))) {
      const threadItems = Array.from(
        document.querySelectorAll("mws-message-wrapper, [data-e2e-message-wrapper]")
      ).filter((item) => !inSidebar(item));
      const lastItem = threadItems.length > 0 ? threadItems[threadItems.length - 1] : null;
      if (lastItem && typeof lastItem.scrollIntoView === "function") {
        try {
          lastItem.scrollIntoView({ block: "end", behavior: "instant" });
        } catch (_e) {}
        await sleep(300);
      } else {
        await sleep(50);
      }
    } else {
      await sleep(typeof container.scrollIntoView === "function" ? 350 : 50);
    }

    if (dir === "top" || dir === "bottom") break;
  }

  const finalState = readScrollState(container);
  const scrollPercent =
    finalState.maxScroll > 0
      ? Math.min(100, Math.max(0, Math.round((finalState.visualTop / finalState.maxScroll) * 100)))
      : 100;

  return {
    direction: dir,
    passes: stepCount,
    container: containerLabel,
    scroll_top: Math.round(finalState.visualTop),
    scroll_height: Math.round(finalState.scrollHeight),
    client_height: Math.round(finalState.clientHeight),
    scroll_percent: scrollPercent,
    at_top: finalState.maxScroll === 0 || finalState.visualTop <= 2,
    at_bottom: finalState.maxScroll === 0 || finalState.visualTop >= finalState.maxScroll - 2,
  };
}

/**
 * Fetches `blob:` or same-origin media elements stamped with `data-nexus-media-id` into base64 payloads.
 */
async function extractStampedMediaBlobsInFrame(maxItems = 8, maxBytes = 15728640) {
  const querySelectorAllDeep = (selector, rootNode = document) => {
    const results = [];
    const seen = new Set();
    const visitScope = (scope) => {
      if (!scope) return;
      if (typeof scope.querySelectorAll === "function") {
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
        if (node.shadowRoot) visitScope(node.shadowRoot);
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
    return results;
  };
  const nodes = querySelectorAllDeep("[data-nexus-media-id]", document).slice(0, maxItems);
  const items = [];
  for (const el of nodes) {
    const mediaId = el.getAttribute("data-nexus-media-id") || "";
    const src = el.currentSrc || el.src || el.getAttribute("src") || "";
    if (!mediaId || !src || (!src.startsWith("blob:") && !/^https?:\/\//i.test(src))) continue;
    try {
      const resp = await fetch(src);
      if (!resp.ok) continue;
      const blob = await resp.blob();
      if (!blob || blob.size < 1024 || blob.size > maxBytes) continue;
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let binary = "";
      const chunkSize = 0x8000;
      for (let i = 0; i < bytes.length; i += chunkSize) {
        binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
      }
      const tag = (el.tagName || "").toUpperCase();
      items.push({
        media_id: mediaId,
        kind: tag === "VIDEO" ? "video" : tag === "AUDIO" ? "audio" : "image",
        mime_type: blob.type || "application/octet-stream",
        byte_length: blob.size,
        alt: (el.getAttribute("alt") || "").trim(),
        base64_data: btoa(binary),
      });
    } catch (_err) {
      continue;
    }
  }
  return items;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    checkSpaDomReadyInFrame,
    clickElementByRefInFrame,
    scrollTabViewportInFrame,
    extractStampedMediaBlobsInFrame,
  };
}
