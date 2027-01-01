/**
 * dom_extractor.js — Self-contained DOM-to-Markdown extractor for Nexus Browser Bridge.
 *
 * Loaded into the MV3 service worker via `importScripts("dom_extractor.js")` in `background.js`
 * (and `require("./dom_extractor.js")` in Node.js DOM tests). Because Chrome serializes
 * `extractTabMarkdownReadOnly` via `.toString()` into target tabs, it MUST stay 100% self-contained
 * with zero references to outer closures or module-level variables.
 */

/**
 * Self-contained function injected into target tabs via `chrome.scripting.executeScript`.
 *
 * IMPORTANT: Because Chrome serializes this function to run inside the target tab's isolated world,
 * it MUST NOT reference any outer closures or global variables from `background.js`.
 * Reads the live DOM into clean Markdown (with optional CSS `selector` scoping and pre-truncation
 * `textFilter` heading/line slicing) and, only when `includeRefs === true`, stamps transient
 * `data-nexus-ref` handles onto visible form controls and safe read-only GET filter submits.
 *
 * Signature & Parameters:
 * - `maxChars` (`number`): Maximum character budget for the returned Markdown string (default `20000`).
 * - `includeRefs` (`boolean`, default `false`): When true, stamp `data-nexus-ref` attributes onto visible controls.
 * - `selector` (`string | null`, default `null`): Optional CSS selector scoping extraction to matching elements.
 * - `textFilter` (`string | null`, default `null`): Optional case-insensitive heading/text slice filter applied before truncation.
 */
function extractTabMarkdownReadOnly(maxChars, includeRefs = false, selector = null, textFilter = null, allowSave = false, allowRemoveItem = false) {
  const charBudget = typeof maxChars === "number" && maxChars > 0 ? maxChars : 20000;
  const stampRefs = Boolean(includeRefs);
  const permitSaveRefs = Boolean(allowSave);
  const permitRemoveItemRefs = Boolean(allowRemoveItem);
  const cssSelector = typeof selector === "string" && selector.trim() ? selector.trim() : null;
  const rawTextFilter = typeof textFilter === "string" && textFilter.trim() ? textFilter.trim() : null;

  // Resolves open OR closed Shadow DOM roots in Chrome MV3 isolated worlds (`chrome.dom.openOrClosedShadowRoot`
  // needs zero extra manifest permissions; falls back gracefully to `node.shadowRoot` in Node/VM tests).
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

  // Detect whether this script instance is executing inside an embedded <iframe> vs. top frame
  let isSubframe = false;
  try {
    isSubframe = window.self !== window.top;
  } catch (_e) {
    // Cross-origin access to window.top throws SecurityError, proving this is an iframe
    isSubframe = true;
  }

  const currentUrl = window.location && window.location.href ? window.location.href : "";
  let currentOrigin = "";
  try {
    currentOrigin = currentUrl ? new URL(currentUrl).origin : "";
  } catch (_e) {
    currentOrigin = "";
  }

  // Resolves absolute http(s) or root-relative (`/path`) URLs so SPA conversation links stay clickable
  const resolveAbsoluteHttpUrl = (rawHref) => {
    const trimmed = String(rawHref || "").trim();
    if (!trimmed || trimmed.startsWith("javascript:") || trimmed === "#") return "";
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    if (trimmed.startsWith("/") && !trimmed.startsWith("//") && currentOrigin) {
      return `${currentOrigin}${trimmed}`;
    }
    return "";
  };

  // Deterministic per-frame prefix (`f0` for top frame, `s<hash>` for iframes) so cross-frame refs never collide
  const computeShortHash = (str) => {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(36).slice(0, 5);
  };
  const framePrefix = isSubframe ? `s${computeShortHash(currentUrl || "sub")}` : "f0";
  // 2-char base36 URL fingerprint combined with a monotonically increasing per-frame epoch
  // prevents positional ref collisions across concurrent reads or SPA route switches (even on reloads).
  const computeUrlTag = (urlStr) => computeShortHash(urlStr || "blank").padEnd(2, "0").slice(0, 2);
  const prevWinEpoch = Number((typeof window !== "undefined" && window && window.__nexusRefEpoch) || 0);
  const docElForEpoch = document && document.documentElement ? document.documentElement : null;
  const prevDocEpoch = Number(
    (docElForEpoch && docElForEpoch.getAttribute && docElForEpoch.getAttribute("data-nexus-ref-epoch")) ||
      (document && document.__nexusRefState && document.__nexusRefState.epoch) ||
      0
  );
  const currentRefEpoch = stampRefs ? Math.max(prevWinEpoch, prevDocEpoch) + 1 : 0;
  const currentUrlTag = computeUrlTag(currentUrl);
  if (stampRefs) {
    if (typeof window !== "undefined" && window) {
      window.__nexusRefEpoch = currentRefEpoch;
    }
    if (document) {
      document.__nexusRefState = {
        epoch: currentRefEpoch,
        urlTag: currentUrlTag,
        url: currentUrl,
        prefix: framePrefix,
      };
    }
    if (docElForEpoch && typeof docElForEpoch.setAttribute === "function") {
      docElForEpoch.setAttribute("data-nexus-ref-epoch", String(currentRefEpoch));
      docElForEpoch.setAttribute("data-nexus-ref-url-tag", currentUrlTag);
      docElForEpoch.setAttribute("data-nexus-ref-url", currentUrl);
      docElForEpoch.setAttribute("data-nexus-ref-prefix", framePrefix);
    }
  }
  let refCounter = 0;
  let mediaCounter = 0;
  // Cap icon-only fallback refs per frame so decorative icon grids never flood tool output or SoM badges
  let iconFallbackCounter = 0;
  const MAX_ICON_FALLBACK_REFS = 30;
  // Cap standalone primary-body card/action `<a href>` refs so dense directories never flood SoM badges
  let bodyLinkRefCounter = 0;
  const MAX_BODY_LINK_REFS = 80;
  // Shared element & URL registries prevent double-stamping media or duplicating embedded PDFs/downloads across passes
  const seenMediaEls = new Set();
  const embeddedDocuments = [];
  const seenEmbeddedDocUrls = new Set();
  const downloadLinks = [];
  const seenDownloadUrls = new Set();

  // Recursively queries `rootNode` and any nested open `shadowRoot` subtrees for `selector`.
  // Pass `strict = true` when validating user-supplied CSS selectors so invalid syntax still throws.
  const querySelectorAllDeep = (selector, rootNode = document, strict = false) => {
    const results = [];
    const seen = new Set();
    if (strict && rootNode && typeof rootNode.querySelectorAll === "function") {
      rootNode.querySelectorAll(selector);
    }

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
        // Fallback for lightweight mock shadowRoots that expose `childNodes` without `querySelectorAll`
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
            if (child && child.nodeType === Node.ELEMENT_NODE) {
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

  // Walks one step upward in the composed DOM tree, crossing `ShadowRoot.host` boundaries.
  const getParentOrHost = (node) => {
    if (!node) return null;
    if (node.parentElement) {
      return node.parentElement.host && node.parentElement.host !== node
        ? node.parentElement.host
        : node.parentElement;
    }
    if (node.parentNode) {
      if (node.parentNode.host && node.parentNode.host !== node) return node.parentNode.host;
      if (node.parentNode.nodeType === Node.ELEMENT_NODE) return node.parentNode;
    }
    if (typeof node.getRootNode === "function") {
      try {
        const root = node.getRootNode();
        if (root && root !== node && root.host && root.host !== node) return root.host;
      } catch (_e) {}
    }
    return null;
  };

  // Returns the enclosing custom-element host if `el` sits inside an open `ShadowRoot` (else `null`).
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

  // Clear stale `data-nexus-ref` (+ URL pin) and `data-nexus-media-id` stamps across light DOM and open Shadow DOM
  try {
    if (stampRefs) {
      const priorStamped = querySelectorAllDeep("[data-nexus-ref]", document);
      for (const node of priorStamped) {
        if (node && typeof node.removeAttribute === "function") {
          node.removeAttribute("data-nexus-ref");
          node.removeAttribute("data-nexus-ref-url");
        }
      }
    }
    const priorMedia = querySelectorAllDeep("[data-nexus-media-id]", document);
    for (const mNode of priorMedia) {
      if (mNode && typeof mNode.removeAttribute === "function") {
        mNode.removeAttribute("data-nexus-media-id");
      }
    }
  } catch (_e) {}

  // Hard blocklist ensuring ref stamping, click_ref, and hover_ref never trigger sends, mutations, payments, or deletions
  const BLOCKED_CLICK_RE =
    /\b(send|submit|save|publish|unpublish|republish|relist|re-list|appeal|pay|payment|payout|withdraw|withdrawal|book appointment|apply now|complete application|place order|checkout|purchase|buy now|delete|remove|trash|unsubscribe|confirm|sign out|log out)\b/i;
  // Catches icon-only mutating controls whose text is empty or symbolic (e.g. `class="delete-btn"` or `data-testid="save_button"`)
  const BLOCKED_ATTR_RE =
    /(?:^|[-_\s])(?:send|submit|save|publish|relist|appeal|delete|payment|pay|checkout)[-_](?:btn|button)(?:$|[-_\s])/i;
  // Two-tier safety split when `allowSave === true`: outbound/financial/destructive/OAuth controls stay PERMANENTLY blocked
  // while non-sensitive local modal/profile Save/Update/Done/Confirm/Continue/Next controls expose `(save-gated)` refs.
  const HARD_BLOCKED_CLICK_RE =
    /\b(send|publish|unpublish|republish|relist|re-list|appeal|pay|payment|payout|withdraw|withdrawal|book appointment|apply|apply now|complete application|submit application|place order|checkout|purchase|buy now|delete|remove|trash|unsubscribe|sign out|log out|sign in|log in)\b|continue\s+with\s+(?:google|apple|github|microsoft|linkedin|facebook|sso|email|passkey)/i;
  const HARD_BLOCKED_ATTR_RE =
    /(?:^|[-_\s])(?:send|publish|relist|appeal|delete|remove|payment|pay|checkout|apply|logout|signout)[-_](?:btn|button)(?:$|[-_\s])/i;
  const GATED_SAVE_CLICK_RE =
    /\b(save|update|done|confirm|continue|next|upload(?:\s+file)?|generate\s+report|request\s+report|export|download)\b/i;
  const GATED_SAVE_ATTR_RE =
    /(?:^|[-_\s])(?:save|continue|next|upload|export|download)[-_](?:btn|button)(?:$|[-_\s])/i;
  // Read-only report/export submit controls (e.g. Seller Central `<kat-button label="Generate report">`) stay usable
  // even when `allowSave === false` because they only generate downloadable files; word boundaries handle duplicated
  // shadow-host + inner `<input>` labels ("Generate report Generate report") while rejecting "Generate API Key" or "Send Report".
  const READ_ONLY_REPORT_SUBMIT_RE =
    /\b(?:(?:generate|request|prepare|create|run)\s+report(?:\s+file)?|(?:download|export)\s+(?:report|csv|tsv|txt|xlsx?|pdf|json|file|data))\b/i;
  // Scoped array/card item cleanup (`allowRemoveItem=true` internal-only flag): never permits account/profile/repo/inbox/message deletion.
  const GATED_REMOVE_ITEM_RE = /\b(remove|delete|trash)\b/i;
  const GATED_REMOVE_ATTR_RE =
    /(?:^|[-_\s])(?:remove|delete|trash)[-_](?:btn|button|item|entry|row|icon|can)(?:$|[-_\s])|\b(?:fa-trash|lucide-trash|bi-trash|mdi-trash|mdi-delete|icon-trash)\b/i;
  const HARD_BLOCKED_REMOVE_SCOPE_RE =
    /\b(account|profile|user|workspace|organization|repo|repository|inbox|conversation|thread|message|email|mail|all)\b/i;
  const HARD_BLOCKED_NON_REMOVE_RE =
    /\b(send|publish|unpublish|republish|relist|re-list|appeal|pay|payment|payout|withdraw|withdrawal|book appointment|apply|apply now|complete application|submit application|place order|checkout|purchase|buy now|unsubscribe|sign out|log out|sign in|log in)\b|continue\s+with\s+(?:google|apple|github|microsoft|linkedin|facebook|sso|email|passkey)/i;

  // Detects password, file, payment card, SSN, or banking controls inside a form so sensitive GET forms stay blocked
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
      // Do not fall back to ancestor <form> when explicit `form="..."` failed to resolve
      return null;
    }
    return el.closest ? el.closest("form") : null;
  };

  // Exempts idempotent search/filter submits ONLY inside an explicit `<form method="get">` with zero sensitive fields
  const isSafeReadOnlyGetSubmit = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    const tag = (el.tagName || "").toUpperCase();
    if (tag !== "INPUT" && tag !== "BUTTON") return false;

    const explicitType = ((el.getAttribute && el.getAttribute("type")) || "").trim().toLowerCase();
    const propType = (el.type || explicitType || "").toLowerCase();
    if (explicitType === "reset" || propType === "reset" || explicitType === "image" || propType === "image") {
      return false;
    }
    if (explicitType !== "submit" && propType !== "submit") {
      return false;
    }

    const formEl = resolveOwnerForm(el);
    if (!formEl) return false;

    // Require an explicit `method="get"` (or button `formmethod="get"`); SPA forms omitting `method` stay blocked
    const btnFormMethod = ((el.getAttribute && el.getAttribute("formmethod")) || "").trim().toLowerCase();
    const formMethod = ((formEl.getAttribute && formEl.getAttribute("method")) || "").trim().toLowerCase();
    const isExplicitGet = btnFormMethod ? btnFormMethod === "get" : formMethod === "get";
    if (!isExplicitGet) return false;

    const rawAction =
      ((el.getAttribute && el.getAttribute("formaction")) || (formEl.getAttribute && formEl.getAttribute("action")) || "")
        .trim()
        .toLowerCase();
    if (rawAction.startsWith("javascript:")) return false;

    // Collect every control owned by `formEl` (descendants + HTMLFormControlsCollection `.elements`)
    const controls = [];
    const seenControls = new Set();
    if (typeof formEl.querySelectorAll === "function" || getOpenOrClosedShadowRoot(formEl)) {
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
      const ctrlHost = getShadowHost(ctrl);
      const hostSensitive = ctrlHost && isSingleControlShadowHost(ctrlHost) ? ctrlHost : null;
      const sensitiveHostParts = [];
      let sensHost = ctrlHost;
      while (sensHost && isSingleControlShadowHost(sensHost)) {
        sensitiveHostParts.push(
          sensHost.getAttribute && sensHost.getAttribute("autocomplete"),
          sensHost.getAttribute && sensHost.getAttribute("name"),
          sensHost.id,
          sensHost.getAttribute && sensHost.getAttribute("label"),
          sensHost.getAttribute && sensHost.getAttribute("aria-label")
        );
        sensHost = getShadowHost(sensHost);
      }
      const ctrlHaystack = [
        ctrl.getAttribute && ctrl.getAttribute("autocomplete"),
        ctrl.getAttribute && ctrl.getAttribute("name"),
        ctrl.id,
        ctrl.getAttribute && ctrl.getAttribute("aria-label"),
        ctrl.getAttribute && ctrl.getAttribute("placeholder"),
        ...sensitiveHostParts,
      ]
        .filter(Boolean)
        .join(" ");
      if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) {
        return false;
      }
    }

    return true;
  };

  // Shared control signal collector used by both `isBlockedClickElement` and two-tier `isSafeGatedSaveControl`
  const collectClickBundles = (el) => {
    let iconHintParts = "";
    try {
      const elDataIcon = el.getAttribute ? el.getAttribute("data-icon") || "" : "";
      const elDataAction = el.getAttribute ? el.getAttribute("data-action") || "" : "";
      const childHints = [];
      if (typeof el.querySelector === "function") {
        const iconNode = el.querySelector("svg, i, [data-icon]");
        if (iconNode) {
          childHints.push(
            (iconNode.getAttribute && iconNode.getAttribute("data-icon")) || "",
            (iconNode.getAttribute && iconNode.getAttribute("aria-label")) || "",
            iconNode.className ? String(iconNode.className.baseVal || iconNode.className) : ""
          );
        }
        const useNode = el.querySelector("use");
        if (useNode && useNode.getAttribute) {
          childHints.push(useNode.getAttribute("href") || useNode.getAttribute("xlink:href") || "");
        }
      }
      iconHintParts = [elDataIcon, elDataAction, ...childHints].filter(Boolean).join(" ").toLowerCase();
    } catch (_e) {}

    const attrBundle = [
      el.className ? el.className.toString() : "",
      el.id || "",
      el.getAttribute ? el.getAttribute("name") || "" : "",
      el.getAttribute ? el.getAttribute("data-testid") || "" : "",
      el.getAttribute ? el.getAttribute("data-e2e") || "" : "",
      iconHintParts,
    ]
      .join(" ")
      .toLowerCase();

    const labelledByText = resolveAriaLabelledBy(el);
    const shadowHostLabel = resolveShadowHostLabel(el);
    const labelBundle = [
      el.textContent || "",
      typeof el.value === "string" ? el.value : (el.getAttribute && el.getAttribute("value")) || "",
      (el.getAttribute && el.getAttribute("aria-label")) || "",
      (el.getAttribute && el.getAttribute("title")) || "",
      labelledByText,
      shadowHostLabel,
      iconHintParts,
    ]
      .join(" ")
      .replace(/\s+/g, " ")
      .trim();
    return { attrBundle, labelBundle };
  };

  // Returns true only when `allowSave` is active, the control is a local Save/Update/Done/Confirm button,
  // no hard-blocked outbound/financial/destructive cue matches, and owning `<form>` has no password/payment/SSN inputs
  // (note: `<input type="file">` IS allowed inside save-gated upload forms like Handshake `/docs/new`).
  const isSafeGatedSaveControl = (el, precomputedBundles = null) => {
    if (!permitSaveRefs || !el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
    const { attrBundle, labelBundle } = precomputedBundles || collectClickBundles(el);
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return false;
    if (HARD_BLOCKED_ATTR_RE.test(attrBundle) || (labelBundle && HARD_BLOCKED_CLICK_RE.test(labelBundle))) {
      return false;
    }
    if (!GATED_SAVE_ATTR_RE.test(attrBundle) && !(labelBundle && GATED_SAVE_CLICK_RE.test(labelBundle))) {
      return false;
    }
    const formEl = resolveOwnerForm(el);
    if (formEl) {
      const formControls = querySelectorAllDeep("input, textarea, select", formEl);
      for (const ctrl of formControls) {
        const cTag = (ctrl.tagName || "").toUpperCase();
        const cType = ((ctrl.getAttribute && ctrl.getAttribute("type")) || ctrl.type || "").trim().toLowerCase();
        if (cTag === "INPUT" && cType === "password") return false;
        const sensitiveHostParts = [];
        let sensHost = getShadowHost(ctrl);
        while (sensHost && isSingleControlShadowHost(sensHost)) {
          sensitiveHostParts.push(
            sensHost.getAttribute && sensHost.getAttribute("autocomplete"),
            sensHost.getAttribute && sensHost.getAttribute("name"),
            sensHost.id,
            sensHost.getAttribute && sensHost.getAttribute("label"),
            sensHost.getAttribute && sensHost.getAttribute("aria-label")
          );
          sensHost = getShadowHost(sensHost);
        }
        const ctrlHaystack = [
          ctrl.getAttribute && ctrl.getAttribute("autocomplete"),
          ctrl.getAttribute && ctrl.getAttribute("name"),
          ctrl.id,
          ctrl.getAttribute && ctrl.getAttribute("aria-label"),
          ctrl.getAttribute && ctrl.getAttribute("placeholder"),
          ...sensitiveHostParts,
        ]
          .filter(Boolean)
          .join(" ");
        if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) return false;
      }
    }
    return true;
  };

  // Returns true for read-only report/export submit controls (usable without `allowSave`), provided no hard-blocked
  // outbound/financial/destructive cue matches and any owning `<form>` holds zero password or payment/SSN inputs.
  const isSafeReadOnlyReportSubmit = (el, precomputedBundles = null) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
    const { attrBundle, labelBundle } = precomputedBundles || collectClickBundles(el);
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return false;
    if (HARD_BLOCKED_ATTR_RE.test(attrBundle) || (labelBundle && HARD_BLOCKED_CLICK_RE.test(labelBundle))) {
      return false;
    }
    // Check standalone Download/Export against primary label so stray surrounding text cannot satisfy exact match
    const primaryLabel = (
      (typeof el.value === "string" ? el.value : (el.getAttribute && el.getAttribute("value"))) ||
      el.textContent ||
      (el.getAttribute && el.getAttribute("aria-label")) ||
      resolveShadowHostLabel(el) ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim();
    const matchesReport =
      Boolean(labelBundle && READ_ONLY_REPORT_SUBMIT_RE.test(labelBundle)) ||
      /^(?:download|export)$/i.test(primaryLabel);
    if (!matchesReport) return false;
    const formEl = resolveOwnerForm(el);
    if (formEl) {
      const formControls = querySelectorAllDeep("input, textarea, select", formEl);
      for (const ctrl of formControls) {
        const cTag = (ctrl.tagName || "").toUpperCase();
        const cType = ((ctrl.getAttribute && ctrl.getAttribute("type")) || ctrl.type || "").trim().toLowerCase();
        if (cTag === "INPUT" && cType === "password") return false;
        const sensitiveHostParts = [];
        let sensHost = getShadowHost(ctrl);
        while (sensHost && isSingleControlShadowHost(sensHost)) {
          sensitiveHostParts.push(
            sensHost.getAttribute && sensHost.getAttribute("autocomplete"),
            sensHost.getAttribute && sensHost.getAttribute("name"),
            sensHost.id,
            sensHost.getAttribute && sensHost.getAttribute("label"),
            sensHost.getAttribute && sensHost.getAttribute("aria-label")
          );
          sensHost = getShadowHost(sensHost);
        }
        const ctrlHaystack = [
          ctrl.getAttribute && ctrl.getAttribute("autocomplete"),
          ctrl.getAttribute && ctrl.getAttribute("name"),
          ctrl.id,
          ctrl.getAttribute && ctrl.getAttribute("aria-label"),
          ctrl.getAttribute && ctrl.getAttribute("placeholder"),
          ...sensitiveHostParts,
        ]
          .filter(Boolean)
          .join(" ");
        if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) return false;
      }
    }
    return true;
  };

  // Returns true only when `allowRemoveItem` is active and the button removes a form/card item (never account/profile/inbox/all).
  const isSafeGatedRemoveItemControl = (el, precomputedBundles = null) => {
    if (!permitRemoveItemRefs || !el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
    const { attrBundle, labelBundle } = precomputedBundles || collectClickBundles(el);
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return false;
    if (HARD_BLOCKED_NON_REMOVE_RE.test(labelBundle || "")) return false;
    if (HARD_BLOCKED_REMOVE_SCOPE_RE.test(`${labelBundle || ""} ${attrBundle}`)) return false;
    return GATED_REMOVE_ATTR_RE.test(attrBundle) || Boolean(labelBundle && GATED_REMOVE_ITEM_RE.test(labelBundle));
  };

  const isBlockedClickElement = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return true;
    const tag = (el.tagName || "").toUpperCase();
    // Distinguish explicit `<button type="submit">` from HTML5's implicit `el.type === "submit"`
    // on un-typed `<button>` elements, which only submit when owned by a `<form>`
    const explicitType = ((el.getAttribute && el.getAttribute("type")) || "").trim().toLowerCase();
    const propType = (el.type || "").toLowerCase();
    if (explicitType === "reset" || propType === "reset") return true;
    const bundles = collectClickBundles(el);
    const { attrBundle, labelBundle } = bundles;

    if (
      isSafeReadOnlyReportSubmit(el, bundles) ||
      isSafeGatedSaveControl(el, bundles) ||
      isSafeGatedRemoveItemControl(el, bundles)
    ) {
      return false;
    }

    const isSubmitControl =
      explicitType === "submit" ||
      (tag === "INPUT" && propType === "submit") ||
      (tag === "BUTTON" &&
        !explicitType &&
        propType === "submit" &&
        Boolean(el.form || (el.getAttribute && el.getAttribute("form")) || (el.closest && el.closest("form"))));
    if (isSubmitControl && !isSafeReadOnlyGetSubmit(el)) {
      return true;
    }
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return true;

    if (attrBundle.includes("send-button") || attrBundle.includes("send_button") || BLOCKED_ATTR_RE.test(attrBundle)) {
      return true;
    }

    if (
      labelBundle &&
      HARD_BLOCKED_CLICK_RE.test(labelBundle) &&
      !isSafeReadOnlyGetSubmit(el) &&
      !isSafeGatedRemoveItemControl(el, bundles)
    ) {
      return true;
    }

    return Boolean(labelBundle && BLOCKED_CLICK_RE.test(labelBundle));
  };

  // Returns true if an interactive control or any enclosing single-control shadow host is disabled
  const isControlDisabled = (el) => {
    if (!el) return true;
    if (
      Boolean(el.disabled) ||
      (el.hasAttribute && el.hasAttribute("disabled")) ||
      (el.getAttribute && el.getAttribute("aria-disabled") === "true")
    ) {
      return true;
    }
    let currHost = getShadowHost(el);
    while (currHost && isSingleControlShadowHost(currHost)) {
      if (
        Boolean(currHost.disabled) ||
        (currHost.hasAttribute && currHost.hasAttribute("disabled")) ||
        (currHost.getAttribute && currHost.getAttribute("aria-disabled") === "true")
      ) {
        return true;
      }
      currHost = getShadowHost(currHost);
    }
    return false;
  };

  // Detects clickable styling whether set inline (`style.cursor`) or via CSS stylesheets (`getComputedStyle`)
  const hasPointerCursor = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.style && String(el.style.cursor || "").toLowerCase() === "pointer") return true;
    try {
      const style = window.getComputedStyle(el);
      if (style && String(style.cursor || "").toLowerCase() === "pointer") return true;
    } catch (_e) {}
    return false;
  };

  // Token-aware matcher catching nav/sidebar/menu/tab/pagination/accordion names inside camelCase or CSS-module classes
  const NAV_CONTEXT_CLASS_RE =
    /(?:^|[^a-z])(nav|navbar|sidebar|sidenav|sider|menu|menubar|submenu|flyout|popover|dropdown|rail|tab|tabs|tablist|filter|filters|pagination|paginator|pager|accordion|breadcrumb|expand|collapse)(?:$|[^a-z])/i;
  const PAGINATION_CLASS_RE = /(?:^|[^a-z])(pagination|paginator|pager)(?:$|[^a-z])/i;
  const TAB_CONTEXT_CLASS_RE = /(?:^|[^a-z])(tab|tabs|tablist|filter|filters)(?:$|[^a-z])/i;
  const MENU_CONTEXT_CLASS_RE = /(?:^|[^a-z])(nav|navbar|sidebar|sidenav|sider|menu|menubar|submenu|flyout|rail)(?:$|[^a-z])/i;
  const TOGGLE_TEXT_RE = /^(expand|collapse|show menu|hide menu|open menu|toggle menu)$/i;
  const PAGINATION_TEXT_RE = /^(next|prev|previous|next page|previous page|load more|show more|view more)$/i;
  const NON_CLICKABLE_CONTAINER_TAGS = new Set([
    "P",
    "TD",
    "TH",
    "TR",
    "TABLE",
    "MAIN",
    "BODY",
    "HTML",
    "SECTION",
    "ARTICLE",
    "FORM",
    "FIELDSET",
    "H1",
    "H2",
    "H3",
    "H4",
    "H5",
    "H6",
  ]);
  const INTERACTIVE_DESCENDANT_SELECTOR =
    'button, input:not([type="hidden"]), textarea, select, a[href], [role="button"], [role="tab"], [role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"], [role="treeitem"], [role="link"], [role="checkbox"], [role="radio"], [role="switch"], [role="combobox"], [contenteditable="true"]';
  const BLOCK_CONTENT_DESCENDANT_SELECTOR = "p, h1, h2, h3, h4, h5, h6, ul, ol, table, form";

  // Splits camelCase boundaries (`sideBarMenu` -> `side Bar Menu`) before running token regexes
  const normalizeClassTokens = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return "";
    const raw = [
      el.className ? el.className.toString() : "",
      el.id || "",
      (el.getAttribute && el.getAttribute("data-testid")) || "",
    ].join(" ");
    return raw.replace(/([a-z])([A-Z])/g, "$1 $2");
  };

  // Table group / accordion row & embedded document viewer matchers (Kendo, AG-Grid, Angular Material, generic SPAs)
  const TABLE_GROUP_ROW_CLASS_RE =
    /(?:^|[-_\s])(?:k-grouping-row|k-master-row|grouping-row|group-row|group-header|ag-row-group|expand|expanded|expandable|collapse|collapsed|accordion|hierarchy-cell)(?:$|[-_\s])|k-group|grouping|expandable/i;
  const TABLE_EXPAND_TOGGLE_CLASS_RE =
    /(?:k-i-expand|k-i-collapse|k-icon|chevron|caret|expand|collapse|accordion|toggle|hierarchy)/i;
  const TABLE_COLLAPSED_ICON_RE = /(?:k-i-expand|chevron-right|caret-right|arrow-right|collapsed|plus)/i;
  const TABLE_EXPANDED_ICON_RE = /(?:k-i-collapse|chevron-down|caret-down|arrow-down|expanded|minus)/i;
  const TABLE_GROUP_COUNT_RE = /\(\d+\)\s*$/;
  const TABLE_CHEVRON_GLYPH_RE = /^(?:[▸▾▶▼►◄⊞⊟]\s*|[+\-−](?!\s*[\d$€£¥.,])(?:\s+|$))/;
  const NON_CONTENT_FRAME_RE =
    /recaptcha|hcaptcha|challenges\.cloudflare\.com|doubleclick\.net|googlesyndication\.com|googletagmanager\.com|facebook\.com\/tr|stripe\.com\/v3\/elements-inner/i;
  const DOC_EXT_RE = /\.(pdf|docx?|xlsx?|pptx?|csv|zip)(?:[?#]|$)/i;
  const PDF_URL_RE = /\.pdf(?:[?#]|$)/i;
  const DOC_VIEWER_ROUTE_RE = /\/(?:view-document|document-viewer|pdf-viewer|documents\/view)(?:[/?#]|$)/i;
  const MEDIA_SKIP_CLASS_RE = /\b(?:avatar|emoji|favicon|sprite|pixel|tracking|spinner)\b/i;

  // Resolves safe media/document URLs (`http(s)`, root-relative, `blob:`, and bounded `data:` URIs); rejects active schemes.
  const resolveSafeMediaOrDocUrl = (rawUrl, opts = {}) => {
    const trimmed = String(rawUrl || "").trim();
    if (!trimmed || trimmed === "#" || /^about:blank$/i.test(trimmed)) return "";
    if (/^(?:javascript|vbscript|file|chrome|chrome-extension|edge):/i.test(trimmed)) return "";
    if (opts.allowBlob && /^blob:/i.test(trimmed)) return trimmed;
    if (opts.allowDataPdf && /^data:application\/pdf[;,]/i.test(trimmed)) return trimmed;
    if (opts.allowDataImage && /^data:image\/[a-z0-9.+-]+[;,]/i.test(trimmed)) return trimmed;
    return resolveAbsoluteHttpUrl(trimmed);
  };

  // Visibility check for `<iframe|embed|object|video|audio>` that are listed in `SKIP_TAGS` for plain-text collectors.
  const isEmbeddedNodeHidden = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return true;
    if (el.hasAttribute && (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true")) return true;
    const elTag = (el.tagName || "").toUpperCase();
    // Chromium's UA stylesheet applies `display: none !important` to `<audio>` without `controls`
    // for custom JS audio players (e.g. Instagram voice notes). Check visible ancestors instead.
    if (elTag === "AUDIO" && !(el.hasAttribute && el.hasAttribute("controls"))) {
      let p = el.parentElement;
      while (p && p !== document.body && p !== document.documentElement) {
        if (p.hasAttribute && (p.hasAttribute("hidden") || p.getAttribute("aria-hidden") === "true")) return true;
        try {
          const pStyle = window.getComputedStyle(p);
          if (pStyle && (pStyle.display === "none" || pStyle.visibility === "hidden")) return true;
          if (pStyle && pStyle.opacity !== undefined && pStyle.opacity !== "" && parseFloat(pStyle.opacity) === 0) {
            return true;
          }
        } catch (_e) {}
        p = p.parentElement;
      }
      return false;
    }
    try {
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden")) return true;
      if (style && style.opacity !== undefined && style.opacity !== "" && parseFloat(style.opacity) === 0) {
        return true;
      }
    } catch (_e) {}
    return false;
  };

  // Detects whether `el` sits inside an active modal, dialog, or lightbox preview overlay.
  const isInModalOrLightbox = (el) => {
    let curr = el;
    for (let depth = 0; curr && depth < 12; depth += 1) {
      if (curr.nodeType === Node.ELEMENT_NODE) {
        const cTag = (curr.tagName || "").toUpperCase();
        if (cTag === "BODY" || cTag === "HTML") break;
        const cRole = ((curr.getAttribute && curr.getAttribute("role")) || "").toLowerCase();
        const cCls = (curr.className || "").toString();
        const cTestId = (curr.getAttribute && curr.getAttribute("data-testid")) || "";
        if (
          cTag === "DIALOG" ||
          cRole === "dialog" ||
          cRole === "alertdialog" ||
          (curr.getAttribute && curr.getAttribute("aria-modal") === "true") ||
          /(?:modal|lightbox|preview-overlay|image-viewer)/i.test(`${cCls} ${cTestId}`)
        ) {
          return true;
        }
      }
      curr = getParentOrHost(curr);
    }
    return false;
  };

  // Returns true when `el` sits inside site chrome (`<header>`, `<nav>`, `<footer>`) rather than primary content.
  const isInSiteChrome = (el) => {
    let curr = getParentOrHost(el);
    while (curr) {
      if (curr.nodeType === Node.ELEMENT_NODE) {
        const cTag = (curr.tagName || "").toUpperCase();
        if (cTag === "BODY" || cTag === "HTML") break;
        if (cTag === "HEADER" || cTag === "NAV" || cTag === "FOOTER") return true;
      }
      curr = getParentOrHost(curr);
    }
    return false;
  };

  // Stamps `data-nexus-media-id` on visible images/videos/audio/documents across threads, modals, and primary content.
  // Modal/lightbox & document handles get priority attributes so background thumbnails never crowd them out of the 8-item cap.
  const stampMediaElement = (el, kind, context = "primary", opts = {}) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return null;
    if (seenMediaEls.has(el)) {
      return (el.getAttribute && el.getAttribute("data-nexus-media-id")) || null;
    }
    const existingId = el.getAttribute && el.getAttribute("data-nexus-media-id");
    if (existingId) {
      seenMediaEls.add(el);
      return existingId;
    }
    if (kind === "image") {
      if (isElementHidden(el, false)) return null;
      if (typeof el.closest === "function" && el.closest('mws-link-preview, [class*="link-preview"]')) {
        return null;
      }
      if (context === "primary" && isInSiteChrome(el)) return null;
      const iCls = (el.className || "").toString().toLowerCase();
      if (MEDIA_SKIP_CLASS_RE.test(iCls)) return null;
      const rawSrc = el.currentSrc || el.src || (el.getAttribute && el.getAttribute("src")) || "";
      const safeSrc = resolveSafeMediaOrDocUrl(rawSrc, { allowBlob: true, allowDataImage: true });
      // Messaging-thread MockNodes occasionally omit `src` or use non-standard attrs; keep thread check permissive if `rawSrc` absent
      if (context !== "thread" && !safeSrc) return null;

      // Measure rendered rect first (catches 24x24 CSS icons backed by large PNGs), then natural/attribute dimensions
      let rectW = 0;
      let rectH = 0;
      if (typeof el.getBoundingClientRect === "function") {
        try {
          const rect = el.getBoundingClientRect();
          if (rect) {
            rectW = Number(rect.width || 0);
            rectH = Number(rect.height || 0);
          }
        } catch (_e) {}
      }
      const natW = Number(el.naturalWidth || 0);
      const natH = Number(el.naturalHeight || 0);
      const attrW = Number((el.getAttribute && el.getAttribute("width")) || 0);
      const attrH = Number((el.getAttribute && el.getAttribute("height")) || 0);

      if (context === "thread") {
        if (attrW > 0 && attrW <= 40) return null;
        if (rectW > 0 && rectW <= 40) return null;
      } else if (context === "modal") {
        if ((rectW > 0 && rectW < 80) || (rectH > 0 && rectH < 60)) return null;
        if (rectW === 0 && rectH === 0 && ((attrW > 0 && attrW < 80) || (attrH > 0 && attrH < 60))) return null;
        if (rectW === 0 && rectH === 0 && attrW === 0 && attrH === 0 && ((natW > 0 && natW < 80) || (natH > 0 && natH < 60))) return null;
      } else {
        // Primary content: require explicit/natural/rendered evidence >= 120x80 so decorative icons & avatars stay excluded
        const hasRendered = rectW > 0 || rectH > 0;
        const hasNatural = natW > 0 || natH > 0;
        const hasAttr = attrW > 0 || attrH > 0;
        if (hasRendered) {
          if ((rectW > 0 && rectW < 120) || (rectH > 0 && rectH < 80)) return null;
        } else if (hasNatural) {
          if ((natW > 0 && natW < 120) || (natH > 0 && natH < 80)) return null;
        } else if (hasAttr) {
          if ((attrW > 0 && attrW < 120) || (attrH > 0 && attrH < 80)) return null;
        } else {
          return null;
        }
      }
    } else if (kind === "video" || kind === "audio") {
      if (isEmbeddedNodeHidden(el)) return null;
      if (kind === "audio" && context !== "thread") {
        const srcChild =
          typeof el.querySelector === "function" ? el.querySelector("source[src]") : null;
        const rawAudSrc =
          el.currentSrc ||
          el.src ||
          (el.getAttribute && el.getAttribute("src")) ||
          (srcChild && (srcChild.src || (srcChild.getAttribute && srcChild.getAttribute("src")))) ||
          "";
        if (!resolveSafeMediaOrDocUrl(rawAudSrc, { allowBlob: true })) return null;
      }
    }

    seenMediaEls.add(el);
    mediaCounter += 1;
    const mediaId = `media_${mediaCounter}`;
    if (typeof el.setAttribute === "function") {
      el.setAttribute("data-nexus-media-id", mediaId);
      if (context === "modal") el.setAttribute("data-nexus-media-priority", "modal");
      if (kind === "document") el.setAttribute("data-nexus-media-kind", "document");
      if (opts.docUrl) el.setAttribute("data-nexus-doc-url", opts.docUrl);
    }
    return mediaId;
  };

  // Deduplicates and records embedded document/PDF viewers (`<iframe>`, `<embed>`, `<object>`, top-level PDF).
  const recordEmbeddedDocument = (el, kind, rawUrl, mimeType = "", title = "") => {
    const safeUrl = resolveSafeMediaOrDocUrl(rawUrl, { allowBlob: true, allowDataPdf: true });
    if (!safeUrl || NON_CONTENT_FRAME_RE.test(safeUrl)) return null;
    const normMime = String(mimeType || "").trim().toLowerCase();
    const isPdfLike =
      normMime.includes("pdf") ||
      PDF_URL_RE.test(safeUrl) ||
      /^data:application\/pdf/i.test(safeUrl) ||
      /^blob:/i.test(safeUrl) ||
      (kind === "iframe" && DOC_VIEWER_ROUTE_RE.test(currentUrl));
    const dedupeKey = `${kind}|${safeUrl}`;
    if (seenEmbeddedDocUrls.has(dedupeKey)) {
      return embeddedDocuments.find((d) => `${d.kind}|${d.url}` === dedupeKey) || null;
    }
    seenEmbeddedDocUrls.add(dedupeKey);
    let mediaId = null;
    if (isPdfLike && el) {
      mediaId = stampMediaElement(el, "document", "modal", { docUrl: safeUrl });
    }
    const entry = {
      kind,
      url: safeUrl,
      mime_type: normMime || (PDF_URL_RE.test(safeUrl) || /^data:application\/pdf/i.test(safeUrl) ? "application/pdf" : ""),
      title: String(title || "").replace(/\s+/g, " ").trim(),
      media_id: mediaId,
      is_pdf_like: isPdfLike,
    };
    embeddedDocuments.push(entry);
    return entry;
  };

  // Records deduplicated download/document links (bounded at 25 entries) for `## Embedded Documents & Viewers`.
  const recordDownloadLink = (url, label, filename = "", refId = "") => {
    if (!url || downloadLinks.length >= 25 || seenDownloadUrls.has(url)) return;
    seenDownloadUrls.add(url);
    downloadLinks.push({
      url,
      label: String(label || filename || url).replace(/\s+/g, " ").trim().slice(0, 120),
      filename: String(filename || "").trim(),
      ref_id: refId || "",
    });
  };

  // Resolves a safe, non-destructive expand/collapse toggle handle for table grouping/accordion rows (`<tr>`/`<td>`).
  // Strictly enforces `isControlDisabled` and `isBlockedClickElement` on both the inner toggle and the row itself.
  const resolveTableRowToggle = (tr, cells) => {
    if (!stampRefs || !tr || tr.nodeType !== Node.ELEMENT_NODE) return null;
    if (isElementHidden(tr, false)) return null;

    const trClass = (tr.className || "").toString();
    const trAriaExp = tr.getAttribute && tr.getAttribute("aria-expanded");
    const trHasExp = trAriaExp === "true" || trAriaExp === "false";
    const trHasGroupClass = TABLE_GROUP_ROW_CLASS_RE.test(trClass);
    const trHasOnClick = Boolean(tr.hasAttribute && tr.hasAttribute("onclick"));
    const trPointer = hasPointerCursor(tr);

    // Search for explicit inner expand/collapse toggle controls (e.g. Kendo `<a class="k-icon k-i-expand">`, chevrons, `td[aria-expanded]`)
    let innerToggle = null;
    const toggleCandidates = [];
    if (typeof tr.querySelectorAll === "function" || getOpenOrClosedShadowRoot(tr)) {
      try {
        for (const cand of querySelectorAllDeep(
          '[aria-expanded], [class*="k-i-expand"], [class*="k-i-collapse"], [class*="chevron"], [class*="caret"], [class*="expand"], [class*="collapse"], [class*="toggle"], [class*="hierarchy"], button, a',
          tr
        )) {
          if (!cand || isElementHidden(cand, false)) continue;
          const cTag = (cand.tagName || "").toUpperCase();
          const cCls = (cand.className || "").toString();
          const cAriaExp = cand.getAttribute && cand.getAttribute("aria-expanded");
          const isExplicitToggle =
            cAriaExp === "true" ||
            cAriaExp === "false" ||
            TABLE_EXPAND_TOGGLE_CLASS_RE.test(cCls) ||
            (cTag === "A" && /^(?:#|javascript:.*|)$/i.test(String((cand.getAttribute && cand.getAttribute("href")) || "").trim()) && (trHasGroupClass || trHasExp));
          if (isExplicitToggle) toggleCandidates.push(cand);
        }
      } catch (_e) {}
    }
    if (toggleCandidates.length > 0) {
      innerToggle = toggleCandidates[0];
    }

    // Detect clickable `<td>` toggle cells (e.g. `<td style="cursor: pointer">▸ Building Documents (22)</td>` or `colspan` group row)
    let toggleCell = null;
    for (const td of cells) {
      if (!td || isElementHidden(td, false)) continue;
      const tdCls = (td.className || "").toString();
      const tdAriaExp = td.getAttribute && td.getAttribute("aria-expanded");
      const tdText = (td.textContent || "").replace(/\s+/g, " ").trim();
      const tdPointer = hasPointerCursor(td);
      const tdOnClick = Boolean(td.hasAttribute && td.hasAttribute("onclick"));
      const tdTabRaw = td.getAttribute ? td.getAttribute("tabindex") : null;
      const tdFocusable = tdTabRaw !== null && tdTabRaw !== "" && Number(tdTabRaw) >= 0;
      const tdHasColspan = Boolean(td.hasAttribute && td.hasAttribute("colspan") && Number(td.getAttribute("colspan")) > 1);
      const tdHasToggleCue =
        tdAriaExp === "true" ||
        tdAriaExp === "false" ||
        TABLE_EXPAND_TOGGLE_CLASS_RE.test(tdCls) ||
        TABLE_CHEVRON_GLYPH_RE.test(tdText) ||
        (tdHasColspan && (trHasGroupClass || tdPointer || tdOnClick || TABLE_GROUP_COUNT_RE.test(tdText))) ||
        (tdPointer && (tdOnClick || tdFocusable || trHasGroupClass || TABLE_GROUP_COUNT_RE.test(tdText)));
      if (tdHasToggleCue) {
        toggleCell = td;
        break;
      }
    }

    const rowLooksExpandable =
      trHasExp ||
      trHasGroupClass ||
      Boolean(innerToggle) ||
      Boolean(toggleCell) ||
      ((trPointer || trHasOnClick) && cells.some((c) => TABLE_GROUP_COUNT_RE.test((c.textContent || "").trim()) || TABLE_CHEVRON_GLYPH_RE.test((c.textContent || "").trim())));
    if (!rowLooksExpandable) return null;

    // Choose the most precise DOM target: inner icon/link -> toggle cell -> row itself
    const targetEl = innerToggle || toggleCell || tr;
    // Enforce safety blocks on BOTH the chosen target AND the full row so mutating/payment rows never get stamped
    if (isControlDisabled(targetEl) || isControlDisabled(tr)) return null;
    if (isBlockedClickElement(targetEl) || isBlockedClickElement(tr)) return null;

    const rawStateEl = (innerToggle && innerToggle.hasAttribute && innerToggle.hasAttribute("aria-expanded") && innerToggle) ||
      (toggleCell && toggleCell.hasAttribute && toggleCell.hasAttribute("aria-expanded") && toggleCell) ||
      (trHasExp && tr) ||
      null;
    let stateSuffix = "";
    if (rawStateEl) {
      const expVal = rawStateEl.getAttribute("aria-expanded");
      if (expVal === "true") stateSuffix = ", expanded";
      else if (expVal === "false") stateSuffix = ", collapsed";
    } else {
      const classCue = `${trClass} ${(targetEl.className || "").toString()} ${toggleCell ? (toggleCell.className || "").toString() : ""}`;
      const glyphText = (toggleCell ? toggleCell.textContent : tr.textContent || "").trim();
      if (TABLE_EXPANDED_ICON_RE.test(classCue) || /^[▾▼⊟]/.test(glyphText)) stateSuffix = ", expanded";
      else if (TABLE_COLLAPSED_ICON_RE.test(classCue) || /^[▸▶►⊞]/.test(glyphText)) stateSuffix = ", collapsed";
    }

    const primaryCellIdx = Math.max(0, toggleCell ? cells.indexOf(toggleCell) : cells.findIndex((c) => Boolean((c.textContent || "").trim())));
    const rowLabel = (
      (cells[primaryCellIdx] ? cells[primaryCellIdx].textContent : "") ||
      tr.textContent ||
      (targetEl.getAttribute && (targetEl.getAttribute("aria-label") || targetEl.getAttribute("title"))) ||
      ""
    )
      .replace(/\s+/g, " ")
      .replace(/\|/g, "\\|")
      .trim()
      .slice(0, 120);
    if (!rowLabel) return null;

    return { targetEl, stateSuffix, cellIdx: primaryCellIdx, label: rowLabel };
  };

  // Walks up to 6 ancestors (stopping at document shells) to classify nav, sidebar, tab, or pagination context
  const inspectNavContext = (el) => {
    const ctx = { inChrome: false, inMenu: false, inTabs: false, inPagination: false };
    let curr = el;
    for (let depth = 0; curr && depth < 7; depth += 1) {
      if (curr.nodeType === Node.ELEMENT_NODE) {
        const cTag = (curr.tagName || "").toUpperCase();
        if (cTag === "BODY" || cTag === "HTML") break;
        const cRole = ((curr.getAttribute && curr.getAttribute("role")) || "").toLowerCase();
        const tokens = normalizeClassTokens(curr);
        if (
          cTag === "NAV" ||
          cTag === "ASIDE" ||
          cTag === "HEADER" ||
          cRole === "navigation" ||
          cRole === "menubar" ||
          cRole === "menu" ||
          cRole === "tablist" ||
          cRole === "tree" ||
          cRole === "toolbar" ||
          cRole === "listbox" ||
          NAV_CONTEXT_CLASS_RE.test(tokens)
        ) {
          ctx.inChrome = true;
        }
        if (
          cTag === "NAV" ||
          cTag === "ASIDE" ||
          cRole === "navigation" ||
          cRole === "menubar" ||
          cRole === "menu" ||
          cRole === "tree" ||
          MENU_CONTEXT_CLASS_RE.test(tokens)
        ) {
          ctx.inMenu = true;
        }
        if (cRole === "tablist" || TAB_CONTEXT_CLASS_RE.test(tokens)) {
          ctx.inTabs = true;
        }
        if (PAGINATION_CLASS_RE.test(tokens)) {
          ctx.inPagination = true;
        }
        if (cTag === "MAIN" || cRole === "main") break;
      }
      curr = getParentOrHost(curr);
    }
    return ctx;
  };

  // Extracts plain visible text from a control without recursively stamping nested child refs
  const extractControlLabel = (el, includeTooltipAttrs = true) => {
    if (!el) return "";
    const collectVisibleText = (node) => {
      if (!node) return "";
      if (node.nodeType === Node.TEXT_NODE) return node.nodeValue || "";
      if (node.nodeType !== Node.ELEMENT_NODE) return "";
      const cTag = (node.tagName || "").toUpperCase();
      if (SKIP_TAGS.has(cTag) || isElementHidden(node, false)) return "";
      let out = "";
      if (cTag === "SLOT" && typeof node.assignedNodes === "function") {
        try {
          for (const assigned of node.assignedNodes({ flatten: true })) {
            out += collectVisibleText(assigned);
          }
          if (out.trim()) return out;
        } catch (_e) {}
      }
      const nodeSr = getOpenOrClosedShadowRoot(node);
      if (nodeSr && nodeSr.childNodes) {
        for (const sc of nodeSr.childNodes) out += collectVisibleText(sc);
      }
      if (node.childNodes) {
        for (const lc of node.childNodes) out += collectVisibleText(lc);
      }
      return out;
    };
    const visibleText = collectVisibleText(el).replace(/\s+/g, " ").trim();
    if (visibleText) return visibleText;
    if (!includeTooltipAttrs) return "";
    const attrLbl =
      (el.getAttribute &&
        (el.getAttribute("aria-label") ||
          el.getAttribute("title") ||
          el.getAttribute("data-tooltip") ||
          el.getAttribute("data-title") ||
          el.getAttribute("data-label"))) ||
      "";
    if (attrLbl.trim()) return attrLbl.replace(/\s+/g, " ").trim();
    const labelledBy = resolveAriaLabelledBy(el);
    if (labelledBy) return labelledBy;
    const hostLbl = resolveShadowHostLabel(el);
    if (hostLbl) return hostLbl;
    // Icon-only fallback: read `<img alt="...">` or `<svg aria-label>` / `<svg><title>`
    if (typeof el.querySelector === "function") {
      try {
        const img = el.querySelector("img[alt]");
        const imgAlt = img ? (img.getAttribute("alt") || "").replace(/\s+/g, " ").trim() : "";
        if (imgAlt) return imgAlt;
        const svg = el.querySelector("svg");
        if (svg) {
          const svgAria = (svg.getAttribute && svg.getAttribute("aria-label")) || "";
          if (svgAria.trim()) return svgAria.replace(/\s+/g, " ").trim();
          const svgTitle = svg.querySelector && svg.querySelector("title");
          const svgTitleTxt = svgTitle ? (svgTitle.textContent || "").replace(/\s+/g, " ").trim() : "";
          if (svgTitleTxt) return svgTitleTxt;
        }
      } catch (_e) {}
    }
    return "";
  };

  // Formats compact state metadata (selected / expanded / collapsed) for ARIA tabs, trees, and accordions
  const getControlStateSuffix = (el, tag) => {
    const states = [];
    if (el.getAttribute && el.getAttribute("aria-selected") === "true") {
      states.push("selected");
    }
    const ariaExp = el.getAttribute && el.getAttribute("aria-expanded");
    if (ariaExp === "true") states.push("expanded");
    else if (ariaExp === "false") states.push("collapsed");
    else if (tag === "SUMMARY" && el.parentElement && el.parentElement.tagName && el.parentElement.tagName.toUpperCase() === "DETAILS") {
      states.push(el.parentElement.hasAttribute("open") ? "expanded" : "collapsed");
    }
    return states.length > 0 ? `, ${states.join(", ")}` : "";
  };

  // Rescues unlabeled icon-only buttons/toggles via semantic attributes (`data-testid`, `data-icon`,
  // `<svg aria-label>`, `<use href>`, icon library classes) while keeping safety-blocked icons unstamped.
  const extractIconFallbackLabel = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return "";
    const ICON_CLASS_RE = /(?:^|\s)(?:fa|bi|lucide|icon|mdi|ri)-([a-z0-9-]{2,32})/i;
    const cleanToken = (raw) => {
      if (!raw || typeof raw !== "string") return "";
      let s = raw.trim();
      if (!s) return "";
      // Strip SVG fragment prefixes (`#icon-chevron-right` -> `chevron-right`) and trailing random hashes
      if (s.includes("#")) s = s.split("#").pop() || s;
      s = s.replace(/^icon[-_]/i, "").replace(/[-_][a-f0-9]{6,}$/i, "");
      s = s.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim().toLowerCase();
      if (!s || s.length < 2 || /^(?:svg|img|btn|button|icon|fa|bi|mdi|ri)$/i.test(s)) return "";
      return s.slice(0, 40);
    };

    const rawCandidates = [];
    if (el.getAttribute) {
      for (const attr of ["data-testid", "data-test", "data-qa", "data-icon", "data-action", "name"]) {
        const val = el.getAttribute(attr);
        if (val) rawCandidates.push(val);
      }
    }

    let hasVisualIconChild = false;
    const iconChild =
      typeof el.querySelector === "function" ? el.querySelector("svg, i, img, span[class*='icon'], [data-icon]") : null;
    if (iconChild) {
      hasVisualIconChild = true;
      if (iconChild.getAttribute) {
        const svgAria = iconChild.getAttribute("aria-label") || "";
        const childDataIcon = iconChild.getAttribute("data-icon") || "";
        if (svgAria) rawCandidates.push(svgAria);
        if (childDataIcon) rawCandidates.push(childDataIcon);
      }
      const clsStr = iconChild.className ? String(iconChild.className.baseVal || iconChild.className) : "";
      const clsMatch = clsStr.match(ICON_CLASS_RE);
      if (clsMatch && clsMatch[1]) rawCandidates.push(clsMatch[1]);
    }

    if (typeof el.querySelector === "function") {
      const useEl = el.querySelector("use");
      if (useEl && useEl.getAttribute) {
        const useHref = useEl.getAttribute("href") || useEl.getAttribute("xlink:href") || "";
        if (useHref) {
          hasVisualIconChild = true;
          rawCandidates.push(useHref);
        }
      }
    }

    const selfCls = el.className ? String(el.className.baseVal || el.className) : "";
    const selfClsMatch = selfCls.match(ICON_CLASS_RE);
    if (selfClsMatch && selfClsMatch[1]) rawCandidates.push(selfClsMatch[1]);

    // Safety guard: reject if ANY extracted hint token matches mutating/destructive blocklists
    const hintHaystack = [selfCls, ...rawCandidates].join(" ").toLowerCase();
    const activeClickRe = permitSaveRefs ? HARD_BLOCKED_CLICK_RE : BLOCKED_CLICK_RE;
    const activeAttrRe = permitSaveRefs ? HARD_BLOCKED_ATTR_RE : BLOCKED_ATTR_RE;
    if (hintHaystack && (activeClickRe.test(hintHaystack) || activeAttrRe.test(hintHaystack))) {
      return "";
    }

    for (const cand of rawCandidates) {
      const cleaned = cleanToken(cand);
      if (cleaned) {
        // Double-check normalized multi-word text (e.g. `deleteRow` -> `delete row`) against safety regex
        if (activeClickRe.test(cleaned)) return "";
        return cleaned;
      }
    }

    // Last-resort generic label strictly for explicit icon-bearing controls without any text or hint token
    if (hasVisualIconChild) {
      const tag = (el.tagName || "").toUpperCase();
      const role = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
      const isExplicitBtn =
        tag === "BUTTON" ||
        role === "button" ||
        Boolean(el.hasAttribute && (el.hasAttribute("aria-expanded") || el.hasAttribute("aria-haspopup")));
      if (isExplicitBtn) return "icon-button";
    }
    return "";
  };

  // Classifies non-input clickable controls (ARIA roles, `<summary>`, disclosure triggers, and compact `cursor: pointer` SPA items)
  const classifyInteractiveElement = (el, navCtx = null) => {
    if (!stampRefs || !el || el.nodeType !== Node.ELEMENT_NODE) return null;
    const tag = (el.tagName || "").toUpperCase();
    const role = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
    const hasPopup = ((el.getAttribute && el.getAttribute("aria-haspopup")) || "").toLowerCase();
    const hasExpandedAttr = Boolean(el.hasAttribute && el.hasAttribute("aria-expanded"));

    // 1. Native <button>
    if (tag === "BUTTON") {
      if (isControlDisabled(el) || isBlockedClickElement(el)) return null;
      const saveTag =
        !isSafeReadOnlyReportSubmit(el) && permitSaveRefs && isSafeGatedSaveControl(el)
          ? " (save-gated)"
          : permitRemoveItemRefs && isSafeGatedRemoveItemControl(el)
          ? " (remove-gated)"
          : "";
      return { kind: "Button", stateSuffix: `${getControlStateSuffix(el, tag)}${saveTag}`, allowEmptyIcon: true };
    }

    // 2. Explicit ARIA interactive roles (skip form-control roles handled earlier in nodeToMarkdown)
    const ROLE_KIND_MAP = {
      button: "Button",
      tab: "Tab",
      menuitem: "MenuItem",
      menuitemcheckbox: "MenuItem",
      menuitemradio: "MenuItem",
      treeitem: "TreeItem",
      option: "Option",
      link: "Link",
    };
    if (Object.prototype.hasOwnProperty.call(ROLE_KIND_MAP, role)) {
      if (isControlDisabled(el) || isBlockedClickElement(el)) return null;
      const allowIcon = role === "button" || role === "tab" || role === "menuitem" || role === "treeitem";
      return { kind: ROLE_KIND_MAP[role], stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: allowIcon };
    }

    // 3. Native disclosure/accordion header <summary>
    if (tag === "SUMMARY") {
      if (isControlDisabled(el) || isBlockedClickElement(el)) return null;
      return { kind: "Accordion", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
    }

    // 4. Disclosure / dropdown / flyout triggers (`aria-expanded` or non-listbox `aria-haspopup`)
    if (hasExpandedAttr || (hasPopup && hasPopup !== "listbox" && hasPopup !== "false")) {
      if (isControlDisabled(el) || isBlockedClickElement(el)) return null;
      return { kind: "Toggle", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: true };
    }

    // 5. Non-semantic clickable SPA elements (`<div>`, `<span>`, `<li>`, custom elements) with pointer cursor / tabindex / onclick / nav context
    const isCustomEl = tag.includes("-");
    if (tag !== "DIV" && tag !== "SPAN" && tag !== "LI" && !isCustomEl) return null;
    if (NON_CLICKABLE_CONTAINER_TAGS.has(tag)) return null;
    if (isControlDisabled(el) || isBlockedClickElement(el)) return null;

    const ctx = navCtx || inspectNavContext(el);
    const tabindexRaw = el.getAttribute ? el.getAttribute("tabindex") : null;
    const isFocusable = tabindexRaw !== null && tabindexRaw !== "" && Number(tabindexRaw) >= 0;
    const hasOnClick = Boolean(el.hasAttribute && el.hasAttribute("onclick"));
    const hasControls = Boolean(el.hasAttribute && el.hasAttribute("aria-controls"));
    const pointer = hasPointerCursor(el);
    const isMenuListItem = tag === "LI" && ctx.inChrome;
    if (!pointer && !isFocusable && !hasOnClick && !hasControls && !isMenuListItem) {
      return null;
    }

    // Anti-wrapper guard: reject tall multi-row panels, product cards, or elements wrapping nested interactive controls
    if (typeof el.getBoundingClientRect === "function") {
      try {
        const rect = el.getBoundingClientRect();
        if (rect && rect.height > 120) return null;
      } catch (_e) {}
    }
    if (typeof el.querySelectorAll === "function" || getOpenOrClosedShadowRoot(el)) {
      try {
        if (querySelectorAllDeep(INTERACTIVE_DESCENDANT_SELECTOR, el).some((d) => d !== el)) return null;
        if (typeof el.querySelectorAll === "function" && el.querySelectorAll(BLOCK_CONTENT_DESCENDANT_SELECTOR).length > 0) {
          return null;
        }
      } catch (_e) {}
    }

    const label = extractControlLabel(el, true);
    if (label && label.length > 80) return null;
    if (!label) return null;
    // Reject multi-segment flex containers that inherit `cursor: pointer` across 3+ sibling spans/divs
    if (tag === "DIV" && el.children && el.children.length > 3 && !ctx.inPagination) {
      return null;
    }
    if (TOGGLE_TEXT_RE.test(label)) {
      return { kind: "Toggle", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
    }
    if (ctx.inPagination || PAGINATION_TEXT_RE.test(label)) {
      return { kind: "Pagination", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
    }
    if (ctx.inTabs) {
      return { kind: "Tab", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
    }
    if (ctx.inMenu) {
      return { kind: "NavItem", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
    }
    return { kind: "Clickable", stateSuffix: getControlStateSuffix(el, tag), allowEmptyIcon: false };
  };

  // Assigns (or reuses if visited in both main and modal walks) an epoch- and URL-pinned `data-nexus-ref` handle
  const assignFormRef = (el) => {
    if (!stampRefs || !el) return "";
    const existingRef = typeof el.getAttribute === "function" ? el.getAttribute("data-nexus-ref") : null;
    if (existingRef) return existingRef;
    refCounter += 1;
    const refId = `${framePrefix}_e${currentRefEpoch}${currentUrlTag}_${refCounter}`;
    if (typeof el.setAttribute === "function") {
      el.setAttribute("data-nexus-ref", refId);
      el.setAttribute("data-nexus-ref-url", currentUrl);
    }
    return refId;
  };
  if (isSubframe) {
    const lowerUrl = currentUrl.toLowerCase();
    // Skip blank, tracking, payment-card, or CAPTCHA iframes with no readable content/forms
    if (
      !lowerUrl ||
      lowerUrl === "about:blank" ||
      lowerUrl.startsWith("javascript:") ||
      /recaptcha|hcaptcha|challenges\.cloudflare\.com|doubleclick\.net|googlesyndication\.com|googletagmanager\.com|facebook\.com\/tr|stripe\.com\/v3\/elements-inner/i.test(
        lowerUrl
      )
    ) {
      return {
        title: "",
        url: currentUrl,
        markdown: "",
        char_count: 0,
        truncated: false,
        is_subframe: true,
        has_form_controls: false,
        ref_epoch: null,
      };
    }
    if (typeof window.innerWidth === "number" && (window.innerWidth < 120 || window.innerHeight < 80)) {
      return {
        title: "",
        url: currentUrl,
        markdown: "",
        char_count: 0,
        truncated: false,
        is_subframe: true,
        has_form_controls: false,
        ref_epoch: null,
      };
    }
  }

  // 1. Extract page metadata (<meta name="description">, canonical URL, OG tags)
  const getMeta = (selectorStr) => {
    const el = document.querySelector(selectorStr);
    return el ? (el.getAttribute("content") || el.getAttribute("href") || "").trim() : "";
  };

  const metaDescription =
    getMeta('meta[name="description"]') ||
    getMeta('meta[property="og:description"]') ||
    "";
  const siteName = getMeta('meta[property="og:site_name"]') || "";

  // 2. Extract structured JSON-LD (<script type="application/ld+json">) if present.
  // Job boards (LinkedIn, Greenhouse, Lever, Workday, Ashby) and retailers embed rich
  // structured data here (e.g. JobPosting salary, location, company, and full description).
  // Store candidate entries alongside their description text so Step 6 can include them
  // ONLY when the live rendered DOM is sparse or missing that schema content.
  const jsonLdEntries = [];
  const ldScripts = document.querySelectorAll('script[type="application/ld+json"]');
  const stripHtmlTags = (htmlStr) => {
    if (!htmlStr || typeof htmlStr !== "string") return "";
    const tmp = document.createElement("div");
    tmp.innerHTML = htmlStr;
    // Run a second pass in case the JSON-LD string contained HTML-escaped tags (e.g. `&lt;p&gt;`)
    const pass1 = tmp.textContent || tmp.innerText || "";
    tmp.innerHTML = pass1;
    return (tmp.textContent || tmp.innerText || "")
      .replace(/<[^>]+>/g, " ")
      .replace(/\\"/g, '"')
      .replace(/\s+/g, " ")
      .trim();
  };

  for (const script of ldScripts) {
    try {
      const raw = (script.textContent || "").trim();
      if (!raw) continue;
      const parsed = JSON.parse(raw);
      const items = Array.isArray(parsed)
        ? parsed
        : parsed && Array.isArray(parsed["@graph"])
        ? parsed["@graph"]
        : [parsed];

      for (const item of items) {
        if (!item || typeof item !== "object") continue;
        const typeVal = Array.isArray(item["@type"]) ? item["@type"].join(", ") : String(item["@type"] || "");
        if (/JobPosting|Product|Article|NewsArticle|SoftwareApplication/i.test(typeVal)) {
          const summaryLines = [`### Structured Schema (${typeVal})`];
          if (item.title || item.name) summaryLines.push(`- **Title:** ${item.title || item.name}`);
          if (item.hiringOrganization && item.hiringOrganization.name) {
            summaryLines.push(`- **Company:** ${item.hiringOrganization.name}`);
          }
          if (item.employmentType) {
            summaryLines.push(
              `- **Employment Type:** ${Array.isArray(item.employmentType) ? item.employmentType.join(", ") : item.employmentType}`
            );
          }
          if (item.datePosted) summaryLines.push(`- **Date Posted:** ${item.datePosted}`);
          if (item.validThrough) summaryLines.push(`- **Valid Through:** ${item.validThrough}`);
          if (item.jobLocation) {
            try {
              const locs = Array.isArray(item.jobLocation) ? item.jobLocation : [item.jobLocation];
              const locStrings = locs
                .map((l) => {
                  const addr = l && l.address ? l.address : {};
                  return [addr.addressLocality, addr.addressRegion, addr.addressCountry].filter(Boolean).join(", ");
                })
                .filter(Boolean);
              if (locStrings.length > 0) summaryLines.push(`- **Location:** ${locStrings.join(" | ")}`);
            } catch (_e) {}
          }
          if (item.baseSalary && item.baseSalary.value) {
            const val = item.baseSalary.value;
            const currency = item.baseSalary.currency || "$";
            const range =
              val.minValue || val.maxValue
                ? `${currency} ${val.minValue ?? ""} - ${val.maxValue ?? ""} (${val.unitText || "YEAR"})`
                : `${currency} ${val.value ?? ""}`;
            summaryLines.push(`- **Base Salary:** ${range}`);
          }
          let cleanDesc = "";
          if (item.description) {
            cleanDesc = stripHtmlTags(String(item.description));
            if (cleanDesc) {
              // Cap at `charBudget` (not hardcoded 4,000) so fallback subpages preserve full text
              summaryLines.push(`- **Schema Description:** ${cleanDesc.slice(0, charBudget)}`);
            }
          }
          if (summaryLines.length > 1) {
            jsonLdEntries.push({
              block: summaryLines.join("\n"),
              descText: cleanDesc,
              fullText: summaryLines.slice(1).join(" "),
            });
          }
        }
      }
    } catch (_err) {
      // Ignore malformed JSON-LD blocks on the page
    }
  }

  // 3. Walk the live DOM read-only to produce clean Markdown
  const SKIP_TAGS = new Set([
    "SCRIPT",
    "STYLE",
    "NOSCRIPT",
    "SVG",
    "CANVAS",
    "IFRAME",
    "OBJECT",
    "EMBED",
    "TEMPLATE",
    "AUDIO",
    "VIDEO",
  ]);

  const BOILERPLATE_TAGS = new Set(["NAV", "FOOTER"]);

  // Preserves CSS opacity-0 hover-reveal <a href> links (e.g. HiringCafe "Apply Directly") inside visible cards
  const isHoverHiddenLink = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE || el.tagName.toUpperCase() !== "A") return false;
    const rawHref = el.href || (el.getAttribute && el.getAttribute("href")) || "";
    if (!resolveAbsoluteHttpUrl(rawHref)) return false;
    if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") return false;
    try {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return false;
    } catch (_e) {}
    return !el.parentElement || !isElementHidden(el.parentElement, false);
  };

  // Preserves visually hidden `<input type="file|checkbox|radio">` controls (e.g. Handshake `Choose File` /
  // `Visible to employers`, LinkedIn/Wellfound `I currently work here`) when anchored inside a visible wrapper or label.
  const isAttachedHiddenInputControl = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE || el.tagName.toUpperCase() !== "INPUT") return false;
    const fType = ((el.getAttribute && el.getAttribute("type")) || el.type || "").toLowerCase();
    if (fType !== "file" && fType !== "checkbox" && fType !== "radio") return false;

    // Non-recursive disabled check breaks the `isElementHidden -> isControlDisabled -> isSingleControlShadowHost -> isElementHidden` cycle
    const isSelfOrNodeDisabled = (n) =>
      Boolean(
        n &&
          (Boolean(n.disabled) ||
            (n.hasAttribute && n.hasAttribute("disabled")) ||
            (n.getAttribute && n.getAttribute("aria-disabled") === "true"))
      );
    if (isSelfOrNodeDisabled(el)) return false;

    const isAncestorChainVisible = (startNode) => {
      let curr = startNode;
      let steps = 0;
      const seenAnc = new Set();
      while (curr && curr.nodeType === Node.ELEMENT_NODE && steps < 32) {
        if (seenAnc.has(curr)) return false;
        seenAnc.add(curr);
        const cTag = (curr.tagName || "").toUpperCase();
        if (cTag === "BODY" || cTag === "HTML") return steps > 0;
        if (isSelfOrNodeDisabled(curr)) return false;
        if (curr.hasAttribute && (curr.hasAttribute("hidden") || curr.getAttribute("aria-hidden") === "true")) {
          return false;
        }
        try {
          const st = window.getComputedStyle(curr);
          if (st && (st.display === "none" || st.visibility === "hidden")) return false;
        } catch (_e) {}
        steps += 1;
        curr = getParentOrHost(curr);
      }
      return steps > 0;
    };

    const parentAnchor = getParentOrHost(el);
    if (parentAnchor && isAncestorChainVisible(parentAnchor)) return true;

    const elId = el.id || "";
    if (elId && typeof document.querySelector === "function") {
      try {
        const safeId =
          typeof CSS !== "undefined" && typeof CSS.escape === "function"
            ? CSS.escape(elId)
            : elId.replace(/["\\]/g, "");
        const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
        const lbl =
          (root && typeof root.querySelector === "function" && root.querySelector(`label[for="${safeId}"]`)) ||
          document.querySelector(`label[for="${safeId}"]`);
        if (lbl && isAncestorChainVisible(lbl)) return true;
      } catch (_e) {}
    }
    return false;
  };

  // Checks if an element is visually hidden via inline attributes, computed CSS, or native `checkVisibility()`
  const isElementHidden = (el, skipBoilerplate) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    const tag = el.tagName.toUpperCase();
    // Never treat `<html>` or `<body>` as hidden when modal scroll/a11y locks apply `<body aria-hidden="true">`
    if (tag === "HTML" || tag === "BODY") return false;
    if (SKIP_TAGS.has(tag)) return true;
    if (skipBoilerplate) {
      if (BOILERPLATE_TAGS.has(tag)) return true;
      // Skip floating chat overlay containers and dialogs during the main document body walk
      // so raw floating drawer noise does not pollute the primary document flow.
      // The dedicated active overlay / chat pass cleanly structures them at the end.
      const cls = (el.className || "").toString();
      if (cls.includes("msg-overlay-container") || cls.includes("chat-window") || cls.includes("chat-overlay")) {
        return true;
      }
      const role = (el.getAttribute && el.getAttribute("role")) || "";
      if (role === "dialog" || role === "alertdialog" || tag === "DIALOG") {
        return true;
      }
      if (el.getAttribute && el.getAttribute("aria-modal") === "true") {
        return true;
      }
    }
    if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") {
      return !isAttachedHiddenInputControl(el);
    }
    const hoverLink = isHoverHiddenLink(el);
    // `display: contents` suppresses an element's own layout box while keeping children rendered
    // (common in Google Contacts `<c-wiz>` wrappers, CSS Grid/Subgrid, and SPA fragments).
    // Chrome's `checkVisibility()` returns `false` for box-less elements, so skip it when `display: contents`.
    let isDisplayContents = false;
    try {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") {
        return !isAttachedHiddenInputControl(el);
      }
      isDisplayContents = style.display === "contents";
      // Catch CSS fade-out / closed transition modals while preserving hover-only external links & MockNode
      if (!hoverLink && style.opacity !== undefined && style.opacity !== "" && parseFloat(style.opacity) === 0) {
        return !isAttachedHiddenInputControl(el);
      }
    } catch (_e) {}
    if (!hoverLink && !isDisplayContents && typeof el.checkVisibility === "function") {
      try {
        if (el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) === false) {
          return !isAttachedHiddenInputControl(el);
        }
      } catch (_e) {}
    }
    return false;
  };

  // Composed-tree ancestor check crossing `ShadowRoot.host` boundaries (avoids `.contains` for MockNode compatibility)
  const isAncestorOf = (ancestor, descendant) => {
    if (!ancestor || !descendant) return false;
    let curr = getParentOrHost(descendant);
    while (curr) {
      if (curr === ancestor) return true;
      curr = getParentOrHost(curr);
    }
    return false;
  };

  const CONTROL_SELECTOR =
    'input:not([type="hidden"]), textarea, select, [role="combobox"], [role="listbox"], [role="checkbox"], [role="radio"], [role="switch"], [contenteditable="true"]';

  // Returns true if `host` wraps at most one visible form control inside its open `shadowRoot`
  // (preventing page/dialog shell hosts from leaking container text onto child inputs).
  const isSingleControlShadowHost = (host) => {
    const hostSr = getOpenOrClosedShadowRoot(host);
    if (!host || !hostSr) return false;
    const innerControls = querySelectorAllDeep(CONTROL_SELECTOR, hostSr);
    let visibleCount = 0;
    for (const ctrl of innerControls) {
      if (!isElementHidden(ctrl, false)) {
        visibleCount += 1;
        if (visibleCount > 1) return false;
      }
    }
    return visibleCount <= 1;
  };

  // Resolves space-separated `aria-labelledby` IDs within `el.getRootNode()` (then `document`).
  const resolveAriaLabelledBy = (el) => {
    const idsRaw = el && el.getAttribute ? (el.getAttribute("aria-labelledby") || "").trim() : "";
    if (!idsRaw) return "";
    const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
    const parts = [];
    for (const id of idsRaw.split(/\s+/)) {
      if (!id) continue;
      let target = null;
      try {
        if (root && typeof root.getElementById === "function") {
          target = root.getElementById(id);
        } else if (root && typeof root.querySelector === "function") {
          const esc =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(id)
              : id.replace(/["\\]/g, "");
          target = root.querySelector(`[id="${esc}"]`);
        }
        if (!target && typeof document.getElementById === "function") {
          target = document.getElementById(id);
        }
      } catch (_e) {}
      if (target) {
        const txt = (target.textContent || "").replace(/\s+/g, " ").trim();
        if (txt) parts.push(txt);
      }
    }
    return parts.join(" ").trim();
  };

  // Extracts visible slotted light-DOM text from a shadow host (e.g. `<kat-checkbox>Seller Role</kat-checkbox>`).
  const getSlottedLightDomText = (host) => {
    if (!host || !host.childNodes || host.childNodes.length === 0) return "";
    if (typeof host.querySelectorAll === "function") {
      try {
        if (host.querySelectorAll("input, textarea, select, form, table").length > 0) return "";
      } catch (_e) {}
    }
    const collectText = (node) => {
      if (!node) return "";
      if (node.nodeType === Node.TEXT_NODE) return node.nodeValue || "";
      if (node.nodeType !== Node.ELEMENT_NODE) return "";
      if (isElementHidden(node, false)) return "";
      const cTag = (node.tagName || "").toUpperCase();
      if (SKIP_TAGS.has(cTag)) return "";
      let out = "";
      if (node.childNodes) {
        for (const child of node.childNodes) out += collectText(child);
      }
      return out;
    };
    let combined = "";
    for (const child of host.childNodes) {
      combined += collectText(child);
    }
    const clean = combined.replace(/\s+/g, " ").trim();
    if (!clean || clean.length > 240) return "";
    return clean;
  };

  // Shadow-host label fallback for web components (Katana `<kat-checkbox>`, Polaris, Lit)
  // whose visible label lives on `el.getRootNode().host` (`label` / `aria-label` / slotted light DOM).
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
      if (outerLbl) {
        const outerTxt = (outerLbl.textContent || "").replace(/\s+/g, " ").trim();
        if (outerTxt && outerTxt.length <= 240) return outerTxt;
      }
      currHost = getShadowHost(currHost);
    }
    return "";
  };

  // Returns visible interactive form controls inside `rootEl` (including open Shadow DOM controls)
  const getVisibleFormControls = (rootEl) => {
    if (!rootEl) return [];
    try {
      const candidates = querySelectorAllDeep(CONTROL_SELECTOR, rootEl);
      const visible = [];
      for (const c of candidates) {
        if (isElementHidden(c, false)) continue;
        // Also verify no light-DOM or shadow-host ancestor up to `rootEl` is hidden
        let ancestorHidden = false;
        let curr = getParentOrHost(c);
        while (curr && curr !== rootEl) {
          if (isElementHidden(curr, false)) {
            ancestorHidden = true;
            break;
          }
          curr = getParentOrHost(curr);
        }
        if (!ancestorHidden) {
          visible.push(c);
        }
      }
      return visible;
    } catch (_e) {
      return [];
    }
  };

  // Recursive DOM-to-Markdown serializer (also traverses open Shadow DOM roots)
  const nodeToMarkdown = (node, listDepth = 0, skipBoilerplate = true) => {
    if (!node) return "";

    // Text node: normalize internal whitespace while preserving single spaces
    if (node.nodeType === Node.TEXT_NODE) {
      const txt = (node.nodeValue || "").replace(/[ \t\r\n]+/g, " ");
      return txt;
    }

    if (node.nodeType !== Node.ELEMENT_NODE) {
      return "";
    }

    const el = node;
    const tag = el.tagName.toUpperCase();

    // Handle embedded document/PDF viewers (`<iframe>`, `<embed>`, `<object>`) and `<video>`/`<audio>`
    // BEFORE `isElementHidden` because `SKIP_TAGS` intentionally excludes them from plain-text label collectors.
    if (tag === "IFRAME" || tag === "EMBED" || tag === "OBJECT") {
      if (isEmbeddedNodeHidden(el)) return "";
      let rectW = 0;
      let rectH = 0;
      if (typeof el.getBoundingClientRect === "function") {
        try {
          const r = el.getBoundingClientRect();
          if (r) {
            rectW = Number(r.width || 0);
            rectH = Number(r.height || 0);
          }
        } catch (_e) {}
      }
      const attrW = Number((el.getAttribute && el.getAttribute("width")) || 0);
      const attrH = Number((el.getAttribute && el.getAttribute("height")) || 0);
      // Skip tiny hidden tracking iframes / 1x1 pixels
      if ((rectW > 0 && rectW < 40) || (rectH > 0 && rectH < 40)) return "";
      if (rectW === 0 && rectH === 0 && ((attrW > 0 && attrW <= 10) || (attrH > 0 && attrH <= 10))) return "";

      let rawDocUrl = "";
      if (tag === "OBJECT") {
        rawDocUrl = (el.getAttribute && el.getAttribute("data")) || el.data || "";
        if (!rawDocUrl && typeof el.querySelector === "function") {
          const param = el.querySelector('param[name="src"], param[name="data"], param[name="movie"]');
          rawDocUrl = param ? (param.getAttribute("value") || "") : "";
        }
      } else {
        rawDocUrl = (el.getAttribute && el.getAttribute("src")) || el.src || "";
      }
      const mimeType = (el.getAttribute && el.getAttribute("type")) || "";
      const frameTitle = (el.getAttribute && (el.getAttribute("title") || el.getAttribute("aria-label") || el.getAttribute("name"))) || "";
      // Chrome's built-in PDF viewer wraps PDFs in `<embed type="application/x-google-chrome-pdf" src="chrome-extension://...">`
      const effectiveUrl =
        /chrome-pdf/i.test(mimeType) && /^chrome-extension:/i.test(rawDocUrl) && PDF_URL_RE.test(currentUrl)
          ? currentUrl
          : rawDocUrl;
      const recorded = recordEmbeddedDocument(el, tag.toLowerCase(), effectiveUrl, /chrome-pdf/i.test(mimeType) ? "application/pdf" : mimeType, frameTitle);
      if (!recorded) return "";
      const displayUrl = /^data:/i.test(recorded.url) ? "(embedded data URI PDF)" : recorded.url;
      const typePart = recorded.mime_type ? ` (${recorded.mime_type})` : "";
      const titlePart = recorded.title ? ` — ${recorded.title}` : "";
      const mediaNote = recorded.media_id ? ` \`[${recorded.media_id}]\`` : "";
      return `\n\n📄 **[Embedded ${tag}${typePart}${titlePart}]:** \`${displayUrl}\`${mediaNote}\n\n`;
    }

    if (tag === "VIDEO" || tag === "AUDIO") {
      if (isEmbeddedNodeHidden(el)) return "";
      const mId = stampMediaElement(el, tag.toLowerCase(), isInModalOrLightbox(el) ? "modal" : "primary");
      if (!mId) return "";
      const icon = tag === "VIDEO" ? "🎬" : "🎙️";
      const label = tag === "VIDEO" ? "Video" : "Audio";
      return `\n${icon} [${label} \`${mId}\`]\n`;
    }

    if (isElementHidden(el, skipBoilerplate)) {
      return "";
    }

    // Collect children (including open or closed shadowRoot children if web components are used)
    const elSr = getOpenOrClosedShadowRoot(el);
    const hasShadowChildren = Boolean(elSr && elSr.childNodes);
    const shadowNodes = hasShadowChildren ? Array.from(elSr.childNodes) : [];
    const lightNodes = el.childNodes ? Array.from(el.childNodes) : [];
    const childNodes = hasShadowChildren ? [...shadowNodes, ...lightNodes] : lightNodes;

    // Detects rich/interactive light-DOM children so plain slotted label text is not suppressed if links/controls exist
    const hasRichLightNodes = (nodes) => {
      for (const n of nodes) {
        if (!n || n.nodeType !== Node.ELEMENT_NODE) continue;
        const nTag = (n.tagName || "").toUpperCase();
        if (
          nTag === "A" ||
          nTag === "IMG" ||
          nTag === "INPUT" ||
          nTag === "TEXTAREA" ||
          nTag === "SELECT" ||
          nTag === "BUTTON" ||
          nTag === "FORM" ||
          nTag === "TABLE" ||
          nTag === "UL" ||
          nTag === "OL" ||
          /^H[1-6]$/.test(nTag)
        ) {
          return true;
        }
        if (n.childNodes && hasRichLightNodes(n.childNodes)) return true;
      }
      return false;
    };

    const renderChildren = (nextListDepth = listDepth) => {
      if (!hasShadowChildren) {
        return lightNodes.map((c) => nodeToMarkdown(c, nextListDepth, skipBoilerplate)).join("");
      }
      const shadowOut = shadowNodes.map((c) => nodeToMarkdown(c, nextListDepth, skipBoilerplate)).join("");
      const lightOut = lightNodes.map((c) => nodeToMarkdown(c, nextListDepth, skipBoilerplate)).join("");
      const normLight = lightOut.replace(/\s+/g, " ").trim().toLowerCase();
      if (
        normLight &&
        normLight.length <= 240 &&
        !hasRichLightNodes(lightNodes) &&
        isSingleControlShadowHost(el) &&
        shadowOut.replace(/\s+/g, " ").toLowerCase().includes(normLight)
      ) {
        // Plain slotted label text was already surfaced inline on the inner shadow control
        return shadowOut;
      }
      return shadowOut + lightOut;
    };

    if (tag === "BR") return "\n";
    if (tag === "HR") return "\n\n---\n\n";

    // Headings H1 - H6
    if (/^H[1-6]$/.test(tag)) {
      const level = Number(tag[1]);
      const text = renderChildren().replace(/\s+/g, " ").trim();
      return text ? `\n\n${"#".repeat(level)} ${text}\n\n` : "";
    }

    // Paragraphs and block containers
    if (tag === "P") {
      const text = renderChildren().trim();
      return text ? `\n\n${text}\n\n` : "";
    }

    if (tag === "BLOCKQUOTE") {
      const text = renderChildren().trim();
      if (!text) return "";
      const quoted = text
        .split("\n")
        .map((l) => `> ${l}`)
        .join("\n");
      return `\n\n${quoted}\n\n`;
    }

    // Preformatted code blocks
    if (tag === "PRE") {
      const rawCode = (el.textContent || "").trim();
      return rawCode ? `\n\n\`\`\`\n${rawCode}\n\`\`\`\n\n` : "";
    }

    if (tag === "CODE" && (!el.parentElement || el.parentElement.tagName.toUpperCase() !== "PRE")) {
      const codeTxt = renderChildren().trim();
      return codeTxt ? `\`${codeTxt}\`` : "";
    }

    // Inline emphasis
    if (tag === "STRONG" || tag === "B") {
      const text = renderChildren().trim();
      return text ? `**${text}**` : "";
    }

    if (tag === "EM" || tag === "I") {
      const text = renderChildren().trim();
      return text ? `*${text}*` : "";
    }

    // Visible images inside active modals/lightboxes and primary content (`save_media=True` capture targets)
    if (tag === "IMG") {
      const mCtx = isInModalOrLightbox(el) ? "modal" : "primary";
      const mId = stampMediaElement(el, "image", mCtx);
      if (!mId) return "";
      const altRaw = ((el.getAttribute && el.getAttribute("alt")) || "").replace(/\s+/g, " ").trim();
      const altSuffix = altRaw && !/^image$/i.test(altRaw) ? `: ${altRaw}` : "";
      return `\n📷 [Image #${mId.replace("media_", "")}${altSuffix} \`(${mId})\`]\n`;
    }

    // Links: preserve href if it resolves to http/https (including root-relative SPA routes),
    // surface downloadable/document links, and stamp `ref=` on nav/sidebar/tab/pagination or SPA action anchors.
    if (tag === "A") {
      const rawText = extractControlLabel(el, true).replace(/\s+/g, " ").trim();
      const downloadAttr = el.hasAttribute && el.hasAttribute("download") ? (el.getAttribute("download") || "") : null;
      const rawHref = el.href || el.getAttribute("href") || "";
      const resolvedHref = resolveAbsoluteHttpUrl(rawHref);
      const isDownloadOrDoc =
        downloadAttr !== null ||
        Boolean(resolvedHref && DOC_EXT_RE.test(resolvedHref)) ||
        /\bdownload\b/i.test(`${rawText} ${(el.getAttribute && el.getAttribute("aria-label")) || ""} ${(el.getAttribute && el.getAttribute("title")) || ""}`);
      if (!rawText && !downloadAttr) return "";
      const displayLabel = rawText || downloadAttr || "Download";
      const navCtx = stampRefs ? inspectNavContext(el) : null;
      const isInlineProseAnchor = (anchorEl, labelLen) => {
        let curr = getParentOrHost(anchorEl);
        for (let d = 0; curr && d < 2; d += 1) {
          const pTag = (curr.tagName || "").toUpperCase();
          if (pTag === "P" || pTag === "BLOCKQUOTE") {
            const pLen = (curr.textContent || "").replace(/\s+/g, " ").trim().length;
            return pLen > labelLen + 45;
          }
          curr = getParentOrHost(curr);
        }
        return false;
      };
      const isOpacityZeroLink = (anchorEl) => {
        try {
          const st = window.getComputedStyle(anchorEl);
          return Boolean(st && st.opacity !== undefined && st.opacity !== "" && parseFloat(st.opacity) === 0);
        } catch (_e) {
          return false;
        }
      };
      if (resolvedHref) {
        let refId = "";
        const eligibleChromeOrDoc = isDownloadOrDoc || Boolean(navCtx && navCtx.inChrome);
        const eligibleBodyActionLink =
          !eligibleChromeOrDoc &&
          bodyLinkRefCounter < MAX_BODY_LINK_REFS &&
          displayLabel.length <= 100 &&
          !isOpacityZeroLink(el) &&
          !isInlineProseAnchor(el, displayLabel.length);
        if (
          stampRefs &&
          (eligibleChromeOrDoc || eligibleBodyActionLink) &&
          !isControlDisabled(el) &&
          !isBlockedClickElement(el)
        ) {
          refId = assignFormRef(el);
          if (refId && eligibleBodyActionLink) {
            bodyLinkRefCounter += 1;
          }
        }
        if (isDownloadOrDoc) {
          recordDownloadLink(resolvedHref, displayLabel, downloadAttr || "", refId);
        }
        const dlNote = downloadAttr ? ` *(download: ${downloadAttr})*` : "";
        if (refId) {
          return `[${displayLabel}](${resolvedHref})${dlNote} \`[ref=${refId}]\``;
        }
        return `[${displayLabel}](${resolvedHref})${dlNote}`;
      }
      if (stampRefs && displayLabel.length <= 120 && !isControlDisabled(el) && !isBlockedClickElement(el)) {
        const tabindexRaw = el.getAttribute ? el.getAttribute("tabindex") : null;
        const isFocusable = tabindexRaw !== null && tabindexRaw !== "" && Number(tabindexRaw) >= 0;
        const trimmedRawHref = String(rawHref || "").trim();
        const hasJsOrHashHref = trimmedRawHref === "#" || /^javascript:/i.test(trimmedRawHref);
        const anchorHost = getShadowHost(el);
        const hostHasPointer = Boolean(anchorHost && hasPointerCursor(anchorHost));
        const hasActionSignal =
          isDownloadOrDoc ||
          hasPointerCursor(el) ||
          hostHasPointer ||
          hasJsOrHashHref ||
          Boolean(navCtx && navCtx.inChrome) ||
          isFocusable ||
          Boolean(el.hasAttribute && el.hasAttribute("onclick"));
        const isSpaBodyAnchor = !isDownloadOrDoc && !Boolean(navCtx && navCtx.inChrome);
        const eligibleSpaBodyAnchor = !isSpaBodyAnchor || bodyLinkRefCounter < MAX_BODY_LINK_REFS;
        if (hasActionSignal && eligibleSpaBodyAnchor) {
          const refId = assignFormRef(el);
          if (refId) {
            if (isSpaBodyAnchor) bodyLinkRefCounter += 1;
            return `\`[Link: ${displayLabel}, ref=${refId}]\``;
          }
        }
      }
      return displayLabel;
    }

    // Unordered and Ordered Lists
    if (tag === "UL" || tag === "OL") {
      const items = [];
      let idx = 1;
      for (const child of childNodes) {
        if (child.nodeType === Node.ELEMENT_NODE && child.tagName.toUpperCase() === "LI") {
          if (isElementHidden(child, skipBoilerplate)) continue;
          const liContent = nodeToMarkdown(child, listDepth + 1, skipBoilerplate)
            .replace(/\n{2,}/g, "\n")
            .trim();
          if (liContent) {
            const indent = "  ".repeat(listDepth);
            const prefix = tag === "OL" ? `${idx}. ` : "- ";
            items.push(`${indent}${prefix}${liContent}`);
            idx += 1;
          }
        }
      }
      return items.length > 0 ? `\n${items.join("\n")}\n` : "";
    }

    if (tag === "LI") {
      if (stampRefs) {
        const liSpec = classifyInteractiveElement(el);
        if (liSpec) {
          const liLabel = extractControlLabel(el, true);
          if (liLabel && liLabel.length <= 80) {
            const refId = assignFormRef(el);
            if (refId) {
              return `\`[${liSpec.kind}: ${liLabel}${liSpec.stateSuffix}, ref=${refId}]\``;
            }
          }
        }
      }
      return renderChildren(listDepth).trim();
    }

    // Tables -> Markdown table rows (stamping refs on expandable/grouping rows & preserving interactive/download/Shadow DOM controls)
    if (tag === "TABLE") {
      // Walks the composed tree (crossing ShadowRoot.host) so nested tables/rows stay cleanly isolated
      const findNearestTagAncestor = (node, targetTag) => {
        let curr = getParentOrHost(node);
        while (curr) {
          if (curr.nodeType === Node.ELEMENT_NODE && (curr.tagName || "").toUpperCase() === targetTag) {
            return curr;
          }
          curr = getParentOrHost(curr);
        }
        return null;
      };
      const rows = querySelectorAllDeep("tr", el).filter((tr) => {
        if (!tr || isElementHidden(tr, false)) return false;
        const ownerTbl = findNearestTagAncestor(tr, "TABLE");
        return !ownerTbl || ownerTbl === el;
      });
      const mdRows = [];
      for (const tr of rows) {
        const rawCells = querySelectorAllDeep("th, td", tr).filter((c) => {
          if (!c || isElementHidden(c, false)) return false;
          const ownerTr = findNearestTagAncestor(c, "TR");
          return !ownerTr || ownerTr === tr;
        });
        const toggleSpec = stampRefs ? resolveTableRowToggle(tr, rawCells) : null;
        const toggleRefId = toggleSpec ? assignFormRef(toggleSpec.targetEl) : "";

        const cells = rawCells.map((cell, cIdx) => {
          if (toggleSpec && toggleRefId && cIdx === toggleSpec.cellIdx) {
            return `\`[Toggle: ${toggleSpec.label}${toggleSpec.stateSuffix}, ref=${toggleRefId}]\``;
          }
          const cellTag = (cell.tagName || "").toUpperCase();
          const plainTxt = (cell.textContent || "").replace(/\s+/g, " ").replace(/\|/g, "\\|").trim();
          if (cellTag === "TH" || querySelectorAllDeep("table", cell).length > 0) {
            return plainTxt;
          }
          // Render `<td>` via `nodeToMarkdown` so links, SPA anchors, buttons, icon controls, and Shadow DOM widgets keep clickable `[ref=...]` handles
          const cellMd = nodeToMarkdown(cell, 0, false).replace(/\s+/g, " ").replace(/\|/g, "\\|").trim();
          return cellMd || plainTxt;
        });
        if (cells.some(Boolean)) {
          mdRows.push(`| ${cells.join(" | ")} |`);
          if (mdRows.length === 1) {
            mdRows.push(`| ${cells.map(() => "---").join(" | ")} |`);
          }
        }
      }
      return mdRows.length > 0 ? `\n\n${mdRows.join("\n")}\n\n` : "";
    }

    // Interactive form controls: serialize inputs, textareas, selects, and custom ARIA widgets
    // (stamping transient `ref=<id>` handles when `stampRefs` is enabled)
    if (tag === "INPUT") {
      const inputType = (el.getAttribute("type") || el.type || "text").toLowerCase();
      if (inputType === "hidden") return "";

      if (inputType === "submit" || inputType === "button" || inputType === "reset") {
        const btnVal = (
          (typeof el.value === "string" ? el.value : el.getAttribute("value")) ||
          el.getAttribute("aria-label") ||
          resolveAriaLabelledBy(el) ||
          resolveShadowHostLabel(el) ||
          ""
        ).trim();
        if (!btnVal) return "";
        // Stamp ref on non-blocked action buttons, safe `<form method="get">` filter submits, `allowSave` Save/Continue, and scoped `allowRemoveItem`
        if (stampRefs && btnVal.length <= 80 && !isBlockedClickElement(el)) {
          const refId = assignFormRef(el);
          if (refId) {
            const saveTag =
              !isSafeReadOnlyReportSubmit(el) && permitSaveRefs && isSafeGatedSaveControl(el)
                ? " (save-gated)"
                : permitRemoveItemRefs && isSafeGatedRemoveItemControl(el)
                ? " (remove-gated)"
                : "";
            return `\n\`[Button: ${btnVal}${saveTag}, ref=${refId}]\`\n`;
          }
        }
        return `\n[Button: ${btnVal}]\n`;
      }

      if (inputType === "file") {
        const refId = stampRefs && !isControlDisabled(el) ? assignFormRef(el) : "";
        const acceptAttr = (el.getAttribute("accept") || "").trim();
        const fileAria =
          (el.getAttribute("aria-label") || "").trim() ||
          resolveAriaLabelledBy(el) ||
          resolveShadowHostLabel(el);
        let selectedNames = "";
        try {
          if (el.files && el.files.length > 0) {
            selectedNames = Array.from(el.files)
              .map((f) => f && f.name)
              .filter(Boolean)
              .join(", ");
          }
        } catch (_e) {}
        const fParts = [];
        if (refId) fParts.push(`ref=${refId}`);
        if (fileAria) fParts.push(`label="${fileAria}"`);
        if (acceptAttr) fParts.push(`accept="${acceptAttr}"`);
        if (selectedNames) fParts.push(`"${selectedNames}"`);
        if (fParts.length === 0) fParts.push("(no file selected)");
        return `\n\`[Input (file): ${fParts.join(", ")}]\`\n`;
      }

      if (inputType === "checkbox" || inputType === "radio") {
        const elChecked = typeof el.checked === "boolean" ? el.checked : el.hasAttribute("checked");
        let hostChecked = false;
        let chkHost = getShadowHost(el);
        while (chkHost && isSingleControlShadowHost(chkHost)) {
          const hVal =
            typeof chkHost.checked === "boolean"
              ? chkHost.checked
              : Boolean(chkHost.hasAttribute && chkHost.hasAttribute("checked"));
          if (hVal) {
            hostChecked = true;
            break;
          }
          chkHost = getShadowHost(chkHost);
        }
        const isChecked = Boolean(elChecked || hostChecked);
        const box = isChecked ? "[x]" : "[ ]";
        const refId = stampRefs ? assignFormRef(el) : "";
        const refTag = refId ? ` [ref=${refId}]` : "";
        const parentLabel = el.closest ? el.closest("label") : null;
        const parentLabelText = parentLabel ? (parentLabel.textContent || "").replace(/\s+/g, " ").trim() : "";
        // Only rely on enclosing `<label>` inline spacing when that `<label>` actually contains visible text
        // (Shadow DOM `<label><slot></slot></label>` leaves `.textContent` empty, needing host-label fallback).
        if (parentLabel && parentLabelText) {
          return `\n${box}${refTag} `;
        }
        const directAria = (el.getAttribute("aria-label") || "").trim() || resolveAriaLabelledBy(el);
        let resolvedLbl = directAria || resolveShadowHostLabel(el);
        // Fallback 1: explicit `<label for="<id>">` linked to custom visually hidden checkbox/radio
        if (!resolvedLbl && el.id && typeof document.querySelector === "function") {
          try {
            const safeId =
              typeof CSS !== "undefined" && typeof CSS.escape === "function"
                ? CSS.escape(el.id)
                : el.id.replace(/["\\]/g, "");
            const root = typeof el.getRootNode === "function" ? el.getRootNode() : null;
            const forLbl =
              (root && typeof root.querySelector === "function" && root.querySelector(`label[for="${safeId}"]`)) ||
              document.querySelector(`label[for="${safeId}"]`);
            if (forLbl && forLbl.textContent) {
              resolvedLbl = forLbl.textContent.replace(/\s+/g, " ").trim().slice(0, 120);
            }
          } catch (_e) {}
        }
        // Fallback 2: compact wrapper containing at most 1 checkbox/radio (e.g. LinkedIn/Wellfound SDUI toggle div)
        if (!resolvedLbl) {
          let wrap = el.parentElement;
          for (let depth = 0; wrap && depth < 2; depth += 1) {
            const wTag = (wrap.tagName || "").toUpperCase();
            if (wTag === "BODY" || wTag === "HTML" || wTag === "FORM" || wTag === "MAIN") break;
            const toggleCount = querySelectorAllDeep('input[type="checkbox"], input[type="radio"]', wrap).length;
            if (toggleCount === 1 && wrap.textContent) {
              const wt = wrap.textContent.replace(/\s+/g, " ").trim();
              if (wt && wt.length <= 120) {
                resolvedLbl = wt;
                break;
              }
            }
            wrap = wrap.parentElement;
          }
        }
        return `\n${box}${refTag}${resolvedLbl ? ` ${resolvedLbl}` : ""}\n`;
      }

      // Never expose raw secrets or stamp fillable refs on password fields
      const isPassword = inputType === "password";
      const rawVal = typeof el.value === "string" ? el.value : el.getAttribute("value") || "";
      const displayVal = isPassword ? (rawVal ? "(redacted)" : "") : rawVal;
      const placeholder = (el.getAttribute("placeholder") || el.getAttribute("aria-placeholder") || "").trim();
      const ariaLabel =
        (el.getAttribute("aria-label") || "").trim() ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el);
      const isRequired = Boolean(
        el.required || el.hasAttribute("required") || el.getAttribute("aria-required") === "true"
      );
      const roleAttr = (el.getAttribute("role") || "").toLowerCase();
      const hasPopup = (el.getAttribute("aria-haspopup") || "").toLowerCase();
      const fieldKind =
        roleAttr === "combobox" || hasPopup === "listbox"
          ? "combobox"
          : roleAttr === "searchbox"
          ? "searchbox"
          : inputType;
      const meta = isRequired ? `${fieldKind}, required` : fieldKind;

      const parentLabel = el.closest ? el.closest("label") : null;
      const parentLabelText = parentLabel
        ? (parentLabel.textContent || "").replace(/\s+/g, " ").trim().toLowerCase()
        : "";
      const refId = stampRefs && !isPassword ? assignFormRef(el) : "";
      const parts = [];
      if (refId) {
        parts.push(`ref=${refId}`);
      }
      if (ariaLabel && !parentLabelText.includes(ariaLabel.toLowerCase())) {
        parts.push(`label="${ariaLabel}"`);
      }
      if (displayVal) {
        parts.push(isPassword ? displayVal : `"${displayVal}"`);
      }
      if (placeholder) {
        parts.push(`placeholder="${placeholder}"`);
      }
      if (parts.length === 0) {
        parts.push("(empty)");
      }
      return `\n\`[Input (${meta}): ${parts.join(", ")}]\`\n`;
    }

    if (tag === "TEXTAREA") {
      const rawVal = typeof el.value === "string" ? el.value : el.textContent || "";
      const cleanVal = rawVal.replace(/\s+/g, " ").trim();
      const placeholder = (el.getAttribute("placeholder") || el.getAttribute("aria-placeholder") || "").trim();
      const ariaLabel =
        (el.getAttribute("aria-label") || "").trim() ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el);
      const isRequired = Boolean(
        el.required || el.hasAttribute("required") || el.getAttribute("aria-required") === "true"
      );
      const meta = isRequired ? "required" : "optional";
      const parentLabel = el.closest ? el.closest("label") : null;
      const parentLabelText = parentLabel
        ? (parentLabel.textContent || "").replace(/\s+/g, " ").trim().toLowerCase()
        : "";
      const refId = stampRefs ? assignFormRef(el) : "";
      const parts = [];
      if (refId) parts.push(`ref=${refId}`);
      if (ariaLabel && !parentLabelText.includes(ariaLabel.toLowerCase())) {
        parts.push(`label="${ariaLabel}"`);
      }
      if (cleanVal) parts.push(`"${cleanVal}"`);
      if (placeholder) parts.push(`placeholder="${placeholder}"`);
      if (parts.length === 0) parts.push("(empty)");
      return `\n\`[Textarea (${meta}): ${parts.join(", ")}]\`\n`;
    }

    if (tag === "SELECT") {
      const isRequired = Boolean(
        el.required || el.hasAttribute("required") || el.getAttribute("aria-required") === "true"
      );
      const isMulti = Boolean(el.multiple || el.hasAttribute("multiple"));
      const ariaLabel =
        (el.getAttribute("aria-label") || "").trim() ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el);
      const options = Array.from(el.querySelectorAll("option"));
      const allLabels = [];
      const selectedLabels = [];
      for (const opt of options) {
        const lbl = (opt.textContent || opt.getAttribute("value") || "").replace(/\s+/g, " ").trim();
        if (!lbl) continue;
        allLabels.push(lbl);
        const optVal = opt.getAttribute("value");
        const isSel = Boolean(
          opt.selected ||
            opt.hasAttribute("selected") ||
            (typeof el.value === "string" && el.value !== "" && (optVal === el.value || lbl === el.value))
        );
        if (isSel) selectedLabels.push(lbl);
      }
      const typeLabel = isMulti ? "Select (multi)" : "Select";
      const reqLabel = isRequired ? " (required)" : "";
      const refId = stampRefs ? assignFormRef(el) : "";
      const parts = [];
      if (refId) parts.push(`ref=${refId}`);
      if (ariaLabel) parts.push(`label="${ariaLabel}"`);
      if (selectedLabels.length > 0) parts.push(`selected="${selectedLabels.join(", ")}"`);
      if (allLabels.length > 0) {
        const shown = allLabels.slice(0, 25);
        const extra = allLabels.length > 25 ? ` (+${allLabels.length - 25} more)` : "";
        parts.push(`options: ${shown.join(" | ")}${extra}`);
      } else {
        parts.push("(no options)");
      }
      return `\n\`[${typeLabel}${reqLabel}: ${parts.join("; ")}]\`\n`;
    }

    // Custom ARIA form controls on non-native elements (e.g. React-Select, Radix, Luma dropdowns)
    const elRole = (el.getAttribute("role") || "").toLowerCase();
    const elHasPopup = (el.getAttribute("aria-haspopup") || "").toLowerCase();

    // Walks upward in the composed tree (crossing ShadowRoot hosts) without `.closest()` so MockNodes stay supported.
    const findAncestorByRoles = (startEl, roleSet, stopAt = null) => {
      let curr = getParentOrHost(startEl);
      while (curr) {
        if (curr.nodeType === Node.ELEMENT_NODE) {
          const r = ((curr.getAttribute && curr.getAttribute("role")) || "").toLowerCase();
          if (roleSet.has(r)) return curr;
        }
        if (stopAt && curr === stopAt) return null;
        curr = getParentOrHost(curr);
      }
      return null;
    };

    const ARIA_TABLE_ROLES = new Set(["table", "grid", "treegrid"]);
    const ARIA_ROW_ROLE = new Set(["row"]);

    // Collects visible `[role="row"]` elements owned directly by `gridEl` (excludes rows inside nested grids).
    const collectOwnedAriaRows = (gridEl) => {
      const rows = [];
      const candidates = querySelectorAllDeep('[role="row"]', gridEl);
      for (const row of candidates) {
        if (!row || row === gridEl || isElementHidden(row, false)) continue;
        // Skip rows inside intermediate hidden ancestors (e.g. collapsed rowgroup or hidden virtual slot)
        let hiddenAncestor = false;
        let p = getParentOrHost(row);
        while (p && p !== gridEl) {
          if (isElementHidden(p, false)) {
            hiddenAncestor = true;
            break;
          }
          p = getParentOrHost(p);
        }
        if (hiddenAncestor) continue;
        const ownerGrid = findAncestorByRoles(row, ARIA_TABLE_ROLES, gridEl);
        if (ownerGrid === gridEl) rows.push(row);
      }
      return rows;
    };

    // Collects visible ARIA header/data cells owned directly by `rowEl` (excludes cells inside nested rows).
    const collectOwnedAriaCells = (rowEl) => {
      const cells = [];
      const candidates = querySelectorAllDeep(
        '[role="columnheader"], [role="rowheader"], [role="gridcell"], [role="cell"]',
        rowEl
      );
      for (const cell of candidates) {
        if (!cell || cell === rowEl || isElementHidden(cell, false)) continue;
        let hiddenAncestor = false;
        let p = getParentOrHost(cell);
        while (p && p !== rowEl) {
          if (isElementHidden(p, false)) {
            hiddenAncestor = true;
            break;
          }
          p = getParentOrHost(p);
        }
        if (hiddenAncestor) continue;
        const ownerRow = findAncestorByRoles(cell, ARIA_ROW_ROLE, rowEl);
        if (ownerRow === rowEl) cells.push(cell);
      }
      return cells;
    };

    // Serializes a single ARIA cell cleanly for GFM tables (escaping pipes and collapsing line breaks).
    const renderAriaCellText = (cellEl) => {
      let cellMd = nodeToMarkdown(cellEl, 0, false).replace(/\s+/g, " ").replace(/\|/g, "\\|").trim();
      if (!cellMd) {
        cellMd = extractControlLabel(cellEl, true).replace(/\s+/g, " ").replace(/\|/g, "\\|").trim();
      }
      return cellMd;
    };

    // Serialize non-native ARIA tables/grids (`role="table"|"grid"|"treegrid"`, e.g. Google Contacts, AG-Grid)
    // as GFM Markdown tables so columns stay aligned and `text_filter` table slicing preserves headers.
    if (tag !== "TABLE" && ARIA_TABLE_ROLES.has(elRole)) {
      const ariaRows = collectOwnedAriaRows(el);
      const parsedRows = ariaRows.map((row) => ({ row, cells: collectOwnedAriaCells(row) }));
      const hasAnyCells = parsedRows.some((entry) => entry.cells.length > 0);
      if (hasAnyCells) {
        const mdRows = [];
        let headerEmitted = false;
        for (const entry of parsedRows) {
          if (entry.cells.length > 0) {
            const cellTexts = entry.cells.map(renderAriaCellText);
            if (cellTexts.some(Boolean)) {
              mdRows.push(`| ${cellTexts.join(" | ")} |`);
              if (!headerEmitted) {
                mdRows.push(`| ${cellTexts.map(() => "---").join(" | ")} |`);
                headerEmitted = true;
              }
            }
          } else {
            // Preserve non-empty divider/group-header rows inside the grid that omit explicit cell roles
            const dividerTxt = nodeToMarkdown(entry.row, 0, false).replace(/\s+/g, " ").trim();
            if (dividerTxt) {
              mdRows.push(dividerTxt);
            }
          }
        }
        if (mdRows.length > 0) {
          return `\n\n${mdRows.join("\n")}\n\n`;
        }
      }
    }

    // Standalone virtualized ARIA rows rendered outside an enclosing `role="grid"`/`role="table"` (e.g. inside `role="list"`)
    if (tag !== "TR" && elRole === "row") {
      const rowCells = collectOwnedAriaCells(el);
      if (rowCells.length >= 2) {
        const cellTexts = rowCells.map(renderAriaCellText);
        if (cellTexts.some(Boolean)) {
          return `\n| ${cellTexts.join(" | ")} |\n`;
        }
      }
    }

    if (elRole === "checkbox" || elRole === "radio" || elRole === "switch") {
      // Avoid double-stamping when a custom host with `role="checkbox"` wraps a visible inner native input
      const roleSr = getOpenOrClosedShadowRoot(el);
      if (roleSr) {
        const innerNativeToggles = querySelectorAllDeep('input[type="checkbox"], input[type="radio"]', roleSr);
        if (innerNativeToggles.some((ctrl) => !isElementHidden(ctrl, false))) {
          return renderChildren();
        }
      }
      const checked = el.getAttribute("aria-checked") === "true" || Boolean(el.checked);
      const box = checked ? "[x]" : "[ ]";
      const refId = stampRefs ? assignFormRef(el) : "";
      const refTag = refId ? ` [ref=${refId}]` : "";
      const txt = (
        renderChildren().replace(/\s+/g, " ").trim() ||
        el.getAttribute("aria-label") ||
        el.getAttribute("label") ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el) ||
        ""
      ).trim();
      return `\n${box}${refTag}${txt ? ` ${txt}` : ""}\n`;
    }

    if (elRole === "combobox" || elHasPopup === "listbox") {
      const isRequired = Boolean(el.getAttribute("aria-required") === "true" || el.hasAttribute("required"));
      const reqLabel = isRequired ? " (required)" : "";
      const ariaLabel =
        (el.getAttribute("aria-label") || "").trim() ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el);
      const ariaPlaceholder = (el.getAttribute("aria-placeholder") || "").trim();
      const innerTxt = renderChildren().replace(/\s+/g, " ").replace(/`/g, "").trim();
      const currentDisplay = innerTxt || (ariaPlaceholder ? `placeholder="${ariaPlaceholder}"` : "(empty)");
      let optionsSuffix = "";
      const controlledId = el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "";
      if (controlledId) {
        const firstId = controlledId.trim().split(/\s+/)[0];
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
        if (listboxEl && !isElementHidden(listboxEl, false)) {
          const optNodes = querySelectorAllDeep('[role="option"]', listboxEl);
          const optTexts = optNodes
            .map((o) => (o.textContent || "").replace(/\s+/g, " ").trim())
            .filter(Boolean);
          if (optTexts.length > 0) {
            const shown = optTexts.slice(0, 25);
            const extra = optTexts.length > 25 ? ` (+${optTexts.length - 25} more)` : "";
            optionsSuffix = `; options: ${shown.join(" | ")}${extra}`;
          }
        }
      }
      const refId = stampRefs ? assignFormRef(el) : "";
      const refPrefix = refId ? `ref=${refId}; ` : "";
      const prefix = ariaLabel ? `label="${ariaLabel}"; ` : "";
      return `\n\`[Dropdown${reqLabel}: ${refPrefix}${prefix}${currentDisplay}${optionsSuffix}]\`\n`;
    }

    if (el.getAttribute("contenteditable") === "true") {
      const refId = stampRefs ? assignFormRef(el) : "";
      const refPrefix = refId ? `ref=${refId}; ` : "";
      const inner = renderChildren().trim();
      if (inner) {
        return refId ? `\n\`[Editable: ref=${refId}]\`\n${inner}\n` : `\n${inner}\n`;
      }
      const ph = (el.getAttribute("aria-placeholder") || el.getAttribute("data-placeholder") || "").trim();
      return ph ? `\n\`[Editable: ${refPrefix}placeholder="${ph}"]\`\n` : `\n\`[Editable: ${refPrefix}(empty)]\`\n`;
    }

    // Stamp non-destructive clickable controls (native `<button>`, ARIA roles, `<summary>`, disclosure toggles,
    // and compact `cursor: pointer` SPA nav/tab/pagination/expand items) using plain labels so nested refs never collide
    if (stampRefs) {
      const interactiveSpec = classifyInteractiveElement(el);
      if (interactiveSpec) {
        const ctrlLabel = extractControlLabel(el, true);
        if (ctrlLabel && ctrlLabel.length <= 80) {
          const refId = assignFormRef(el);
          if (refId) {
            return `\n\`[${interactiveSpec.kind}: ${ctrlLabel}${interactiveSpec.stateSuffix}, ref=${refId}]\`\n`;
          }
        } else if (!ctrlLabel && interactiveSpec.allowEmptyIcon && iconFallbackCounter < MAX_ICON_FALLBACK_REFS) {
          // Rescue unlabeled icon-only buttons/toggles (bounded cap) so cheap models & SoM badges can address them
          const fallbackLbl = extractIconFallbackLabel(el);
          if (fallbackLbl) {
            iconFallbackCounter += 1;
            const refId = assignFormRef(el);
            if (refId) {
              return `\n\`[${interactiveSpec.kind} (icon): ${fallbackLbl}${interactiveSpec.stateSuffix}, ref=${refId}]\`\n`;
            }
          }
        }
      }
    }

    // Structured definition lists (`<dl><dt><dd>`, including single-level grouping `<div>` wrappers)
    // emit paired `- **Term:** Value` lines while keeping inner links and `[ref=...]` controls intact.
    if (tag === "DL") {
      const pairs = [];
      let pendingTerms = [];
      const pushTerm = (dtNode) => {
        const termTxt = (nodeToMarkdown(dtNode, listDepth, skipBoilerplate) || "")
          .replace(/\s+/g, " ")
          .replace(/^\*\*|\*\*$/g, "")
          .trim();
        if (termTxt) pendingTerms.push(termTxt);
      };
      const pushDef = (ddNode) => {
        const defMd = (nodeToMarkdown(ddNode, listDepth + 1, skipBoilerplate) || "")
          .replace(/[ \t]*\n+[ \t]*/g, " ")
          .replace(/\s{2,}/g, " ")
          .trim();
        if (!defMd) return;
        if (pendingTerms.length > 0) {
          pairs.push(`- **${pendingTerms.join(" / ")}:** ${defMd}`);
          pendingTerms = [];
        } else {
          pairs.push(`- ${defMd}`);
        }
      };
      const walkDlLevel = (container, allowWrapperDiv) => {
        const kids = container && container.childNodes ? Array.from(container.childNodes) : [];
        for (const k of kids) {
          if (!k || k.nodeType !== Node.ELEMENT_NODE || isElementHidden(k, skipBoilerplate)) continue;
          const kTag = (k.tagName || "").toUpperCase();
          if (kTag === "DL") continue; // Preserve nested `<dl>` isolation inside `<dd>` serialization
          if (kTag === "DT") {
            pushTerm(k);
          } else if (kTag === "DD") {
            pushDef(k);
          } else if (allowWrapperDiv && (kTag === "DIV" || kTag === "SECTION")) {
            walkDlLevel(k, false);
          }
        }
      };
      walkDlLevel(el, true);
      if (pendingTerms.length > 0) {
        pairs.push(`- **${pendingTerms.join(" / ")}:** (empty)`);
      }
      if (pairs.length > 0) {
        return `\n\n${pairs.join("\n")}\n\n`;
      }
    }

    // Standalone ARIA term/definition pairing outside native `<dl>` (common in React/MUI detail panels)
    if (tag !== "DT" && elRole === "term") {
      const termTxt = renderChildren().replace(/\s+/g, " ").trim();
      if (termTxt) {
        const nextEl = el.nextElementSibling || null;
        const nextRole = nextEl && nextEl.getAttribute ? (nextEl.getAttribute("role") || "").toLowerCase() : "";
        return nextRole === "definition" ? `\n- **${termTxt}:** ` : `\n**${termTxt}:** `;
      }
    }

    if (tag === "LEGEND") {
      const text = renderChildren().replace(/\s+/g, " ").trim();
      return text ? `\n\n**${text}**\n` : "";
    }

    // Block-level layout elements: add newline boundaries so adjacent blocks don't mash words together
    if (
      tag === "DIV" ||
      tag === "SECTION" ||
      tag === "ARTICLE" ||
      tag === "MAIN" ||
      tag === "HEADER" ||
      tag === "ASIDE" ||
      tag === "FORM" ||
      tag === "FIELDSET" ||
      tag === "LABEL" ||
      tag === "TR" ||
      tag === "DT" ||
      tag === "DD"
    ) {
      const inner = renderChildren();
      return inner ? `\n${inner}\n` : "";
    }

    return renderChildren();
  };

  // 3B. Messaging SPA Helpers (Google Messages for Web: Inbox Sidebar + Thread Bubbles + Media)
  // Normalizes timestamp nodes that pair screen-reader full weekdays with `aria-hidden` short labels (e.g. "FridayFri")
  const extractCleanTimestampText = (timeEl) => {
    if (!timeEl) return "";
    let txt = "";
    try {
      txt = nodeToMarkdown(timeEl, 0, false).replace(/\s+/g, " ").trim();
    } catch (_e) {}
    if (!txt) {
      txt = (timeEl.textContent || (timeEl.getAttribute && timeEl.getAttribute("datetime")) || "")
        .replace(/\s+/g, " ")
        .trim();
    }
    if (!txt) return "";
    txt = txt
      .replace(
        /\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s*(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\b/gi,
        "$1"
      )
      .replace(
        /\b(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\s*(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b/gi,
        "$1"
      );
    if (txt.length >= 6 && txt.length % 2 === 0 && txt.slice(0, txt.length / 2) === txt.slice(txt.length / 2)) {
      txt = txt.slice(0, txt.length / 2);
    }
    return txt;
  };

  // Extracts the `<nav>` conversation list before Step 4 boilerplate stripping drops `<nav>`.
  const extractConversationSidebarMarkdown = () => {
    try {
      const seenAnchors = new Set();
      const rawItems = [];
      const itemNodes = document.querySelectorAll("mws-conversation-list-item");
      if (itemNodes && itemNodes.length > 0) {
        for (const item of itemNodes) {
          if (!isElementHidden(item, false)) rawItems.push(item);
        }
      } else {
        const linkNodes = document.querySelectorAll(
          'a[href*="/web/conversations/"], nav a[href*="/conversations/"], aside a[href*="/conversations/"]'
        );
        for (const lnk of linkNodes) {
          if (isElementHidden(lnk, false)) continue;
          const rawHref = lnk.href || (lnk.getAttribute && lnk.getAttribute("href")) || "";
          if (!rawHref || /\/conversations\/new(?:[/?#]|$)/i.test(rawHref)) continue;
          rawItems.push(lnk);
        }
      }

      if (rawItems.length === 0) return "";

      // Cap sidebar items at 200 (raised from 50) so active messaging inboxes don't prematurely stop;
      // still count remaining deduplicated items so agents see when output was capped vs. end-of-inbox.
      const MAX_SIDEBAR_CONVERSATIONS = 200;
      const lines = [];
      let totalUnique = 0;
      for (const item of rawItems) {
        const anchorEl =
          item.tagName && item.tagName.toUpperCase() === "A"
            ? item
            : item.querySelector && item.querySelector('a[href*="/conversations/"], a[href]');
        const rawHref = anchorEl ? anchorEl.href || anchorEl.getAttribute("href") || "" : "";
        const resolvedHref = resolveAbsoluteHttpUrl(rawHref);
        if (resolvedHref && /\/conversations\/new(?:[/?#]|$)/i.test(resolvedHref)) continue;

        const dedupeKey = resolvedHref || item;
        if (seenAnchors.has(dedupeKey)) continue;
        seenAnchors.add(dedupeKey);
        totalUnique += 1;
        if (lines.length >= MAX_SIDEBAR_CONVERSATIONS) continue;

        const nameEl =
          item.querySelector &&
          item.querySelector('[data-e2e-conversation-name], h2, h3, [role="heading"], .name');
        let title = nameEl ? (nameEl.textContent || "").replace(/\s+/g, " ").trim() : "";

        const timeEl =
          item.querySelector &&
          item.querySelector('mws-relative-timestamp, time, [class*="timestamp"]');
        const rawTimeText = timeEl ? (timeEl.textContent || "").replace(/\s+/g, " ").trim() : "";
        const timeText = extractCleanTimestampText(timeEl);

        const snipEl =
          item.querySelector &&
          item.querySelector('mws-conversation-snippet, [data-e2e-conversation-snippet], [class*="snippet"]');
        let snippet = snipEl ? (snipEl.textContent || "").replace(/\s+/g, " ").trim() : "";

        if (!title) {
          const fallbackRaw = (item.textContent || "").replace(/\s+/g, " ").trim();
          title = fallbackRaw.slice(0, 80) || "Conversation";
        }
        if (!snippet) {
          const fullTxt = (item.textContent || "").replace(/\s+/g, " ").trim();
          let rem = fullTxt.replace(title, "").trim();
          if (rawTimeText) rem = rem.replace(rawTimeText, "").trim();
          if (timeText) rem = rem.replace(timeText, "").trim();
          snippet = rem.slice(0, 140);
        }

        const itemClass = (item.className || "").toString();
        const itemAria = (item.getAttribute && item.getAttribute("aria-label")) || "";
        const isUnread =
          (item.getAttribute && item.getAttribute("data-e2e-is-unread") === "true") ||
          /\bunread\b/i.test(itemClass) ||
          /\bunread\b/i.test(itemAria);

        const linkOrTitle = resolvedHref ? `[${title}](${resolvedHref})` : `**${title}**`;
        const unreadPrefix = isUnread ? "**[UNREAD]** " : "";
        const timePart = timeText ? ` (${timeText})` : "";
        const snippetPart = snippet ? ` — ${snippet}` : "";
        let refPart = "";
        if (stampRefs) {
          const clickTarget = anchorEl || item;
          const refId = assignFormRef(clickTarget);
          if (refId) refPart = ` \`[ref=${refId}]\``;
        }
        lines.push(`- ${unreadPrefix}${linkOrTitle}${timePart}${snippetPart}${refPart}`);
      }

      if (lines.length === 0) return "";
      let paginationLine = "";
      const sidebarContainer = document.querySelector("mws-conversations-list, nav");
      if (sidebarContainer && typeof sidebarContainer.querySelectorAll === "function") {
        for (const sBtn of sidebarContainer.querySelectorAll("button")) {
          if (isElementHidden(sBtn, false)) continue;
          const bTxt = (sBtn.textContent || (sBtn.getAttribute && sBtn.getAttribute("aria-label")) || "")
            .replace(/\s+/g, " ")
            .trim();
          if (/load more|more conversations|older/i.test(bTxt)) {
            if (stampRefs && !isBlockedClickElement(sBtn)) {
              const refId = assignFormRef(sBtn);
              paginationLine = `\n\n\`[Button: ${bTxt}, ref=${refId}]\``;
            } else {
              paginationLine = `\n\n[Button: ${bTxt}]`;
            }
            break;
          }
        }
      }
      const countLabel =
        totalUnique > MAX_SIDEBAR_CONVERSATIONS
          ? `${lines.length} of ${totalUnique} visible; capped at ${MAX_SIDEBAR_CONVERSATIONS}`
          : `${lines.length} visible`;
      return `## Inbox Conversations (${countLabel})\n\n${lines.join("\n")}${paginationLine}`;
    } catch (_err) {
      return "";
    }
  };

  // Extracts structured speaker-attributed turns, timestamps, attachments, and compose box from messaging threads.
  const extractMessagingThreadMarkdown = () => {
    try {
      const msgCheck = document.querySelectorAll(
        "mws-message-wrapper, [data-e2e-message-wrapper], main [data-e2e-message-content]"
      );
      if (!msgCheck || msgCheck.length === 0) return null;

      const sidebarRoot = document.querySelector("mws-conversations-list, nav");
      const isInSidebar = (el) => Boolean(sidebarRoot && el && (el === sidebarRoot || isAncestorOf(sidebarRoot, el)));

      // Scope `mainRoot` to the thread pane so sidebar lists/buttons never leak into the active thread section
      let mainRoot = document.querySelector("mws-conversation-container, [data-e2e-conversation-container]");
      if (!mainRoot && msgCheck[0] && msgCheck[0].parentElement) {
        let highestPaneAncestor = null;
        let curr = msgCheck[0].parentElement;
        while (curr && curr !== document.body && curr !== document.documentElement) {
          if (sidebarRoot && (curr === sidebarRoot || isAncestorOf(curr, sidebarRoot))) break;
          highestPaneAncestor = curr;
          curr = curr.parentElement;
        }
        if (highestPaneAncestor) {
          mainRoot = highestPaneAncestor;
        }
      }
      if (!mainRoot) {
        const candidateMain = document.querySelector("main") || document.querySelector('[role="main"]');
        if (candidateMain && (!sidebarRoot || (!isAncestorOf(candidateMain, sidebarRoot) && candidateMain !== sidebarRoot))) {
          mainRoot = candidateMain;
        } else {
          mainRoot = document.body;
        }
      }
      if (!mainRoot) return null;

      // 1. Detect active contact / conversation header
      let participant = "";
      const headerSelectors = [
        "[data-e2e-header-title]",
        "mws-header h2",
        "header h2",
        "h2",
        '[role="heading"]',
      ];
      for (const hSel of headerSelectors) {
        const hEl = mainRoot.querySelector(hSel);
        if (hEl && !isInSidebar(hEl) && !isElementHidden(hEl, false)) {
          const txt = (hEl.textContent || "").replace(/\s+/g, " ").trim();
          if (txt) {
            participant = txt;
            break;
          }
        }
      }
      if (!participant) participant = "Contact";

      // 2. Capture any "Load more" pagination button belonging to the thread pane
      const sectionLines = [`## Active Conversation: ${participant}`];
      const threadButtons = mainRoot.querySelectorAll("button");
      for (const btn of threadButtons) {
        if (isInSidebar(btn) || isElementHidden(btn, false)) continue;
        const bTxt = (btn.textContent || btn.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
        if (/load more|older messages/i.test(bTxt)) {
          if (stampRefs && !isBlockedClickElement(btn)) {
            const refId = assignFormRef(btn);
            sectionLines.push(`\`[Button: ${bTxt}, ref=${refId}]\``);
          } else {
            sectionLines.push(`[Button: ${bTxt}]`);
          }
          break;
        }
      }

      // Compute thread container geometry for spatial speaker alignment fallback
      let containerMidX = null;
      let containerWidth = 0;
      if (typeof mainRoot.getBoundingClientRect === "function") {
        try {
          const rect = mainRoot.getBoundingClientRect();
          if (rect && rect.width > 0) {
            containerMidX = rect.left + rect.width / 2;
            containerWidth = rect.width;
          }
        } catch (_e) {}
      }

      // 3. Walk tombstones and message wrappers in chronological DOM order
      const timelineNodes = mainRoot.querySelectorAll(
        'mws-tombstone, [class*="tombstone"], mws-message-wrapper, [data-e2e-message-wrapper]'
      );
      const seenTimeline = new Set();

      for (const node of timelineNodes) {
        if (isInSidebar(node) || isElementHidden(node, false)) continue;
        // Skip nested duplicates if wrapper contains another matching element
        let nested = false;
        for (const prev of seenTimeline) {
          if (isAncestorOf(prev, node)) {
            nested = true;
            break;
          }
        }
        if (nested) continue;
        seenTimeline.add(node);

        const nTag = (node.tagName || "").toUpperCase();
        const nCls = (node.className || "").toString().toLowerCase();
        if (nTag === "MWS-TOMBSTONE" || nCls.includes("tombstone")) {
          const tombTxt = (node.textContent || "").replace(/\s+/g, " ").trim();
          if (tombTxt) sectionLines.push(`\n### ${tombTxt}`);
          continue;
        }

        // Resolve sender using 3-tier fallback: aria-label -> outgoing attr/class -> bounding box
        let sender = "";
        const ariaCandidates = [node];
        if (typeof node.querySelectorAll === "function") {
          for (const desc of node.querySelectorAll("[aria-label]")) ariaCandidates.push(desc);
        }
        for (const ac of ariaCandidates) {
          const al = ((ac.getAttribute && ac.getAttribute("aria-label")) || "").trim();
          if (!al) continue;
          if (/^You\s+(?:said|sent)\b/i.test(al)) {
            sender = "You";
            break;
          }
          const namedMatch = al.match(/^([^:]{1,60}?)\s+(?:said|sent)\b/i);
          if (namedMatch && namedMatch[1]) {
            sender = namedMatch[1].trim();
            break;
          }
        }

        if (!sender && typeof node.querySelector === "function") {
          const explicitSender = node.querySelector("[data-e2e-sender-name], .sender-name");
          if (explicitSender) {
            const sTxt = (explicitSender.textContent || "").replace(/\s+/g, " ").trim();
            if (sTxt) sender = sTxt;
          }
        }

        if (!sender) {
          const dirTargets = [node];
          if (typeof node.querySelectorAll === "function") {
            for (const d of node.querySelectorAll('[is-outgoing], [data-e2e-is-outgoing], [class*="outgoing"], [class*="incoming"]')) {
              dirTargets.push(d);
            }
          }
          for (const dt of dirTargets) {
            const outAttr =
              (dt.getAttribute && (dt.getAttribute("is-outgoing") || dt.getAttribute("data-e2e-is-outgoing"))) || "";
            const dCls = (dt.className || "").toString().toLowerCase();
            if (outAttr === "true" || /\boutgoing\b|--outgoing|\bfrom-me\b/.test(dCls)) {
              sender = "You";
              break;
            }
            if (outAttr === "false" || /\bincoming\b|--incoming/.test(dCls)) {
              sender = participant;
              break;
            }
          }
        }

        if (!sender && containerMidX !== null && typeof node.getBoundingClientRect === "function") {
          try {
            const bubbleEl =
              (node.querySelector && node.querySelector('[data-e2e-message-content], .msg-content, .text-msg')) || node;
            const bRect = bubbleEl.getBoundingClientRect();
            if (bRect && bRect.width > 0) {
              const bx = bRect.left + bRect.width / 2;
              if (bx > containerMidX + containerWidth * 0.05) sender = "You";
              else if (bx < containerMidX - containerWidth * 0.05) sender = participant;
              else sender = "System";
            }
          } catch (_e) {}
        }
        if (!sender) sender = participant;

        // Extract timestamp
        let timestamp = "";
        const tsEl =
          node.querySelector &&
          node.querySelector('mws-absolute-timestamp, mws-relative-timestamp, time, [class*="timestamp"]');
        if (tsEl) {
          timestamp = extractCleanTimestampText(tsEl);
        }

        // Extract media attachments & stamp `data-nexus-media-id` via shared stamper (prevents double-stamping)
        const mediaMarkers = [];
        const imgNodes = node.querySelectorAll ? node.querySelectorAll("img") : [];
        for (const img of imgNodes) {
          const mediaId = stampMediaElement(img, "image", "thread");
          if (!mediaId) continue;
          const altRaw = ((img.getAttribute && img.getAttribute("alt")) || "").replace(/\s+/g, " ").trim();
          const altSuffix = altRaw && !/^image$/i.test(altRaw) ? `: ${altRaw}` : "";
          mediaMarkers.push(`📷 [Image Attachment #${mediaId.replace("media_", "")}${altSuffix}]`);
        }

        const vidNodes = node.querySelectorAll ? node.querySelectorAll("video, mws-video-attachment, [data-e2e-video-attachment]") : [];
        for (const vid of vidNodes) {
          if (isElementHidden(vid, false)) continue;
          const targetVid = vid.tagName && vid.tagName.toUpperCase() === "VIDEO" ? vid : (vid.querySelector && vid.querySelector("video")) || vid;
          const mediaId = stampMediaElement(targetVid, "video", "thread");
          if (!mediaId) continue;
          mediaMarkers.push(`🎬 [Video Attachment #${mediaId.replace("media_", "")}]`);
        }

        const audNodes = node.querySelectorAll ? node.querySelectorAll("audio, mws-audio-attachment") : [];
        for (const aud of audNodes) {
          if (isElementHidden(aud, false)) continue;
          const targetAud = aud.tagName && aud.tagName.toUpperCase() === "AUDIO" ? aud : (aud.querySelector && aud.querySelector("audio")) || aud;
          const mediaId = stampMediaElement(targetAud, "audio", "thread");
          if (!mediaId) continue;
          mediaMarkers.push(`🎙️ [Audio Attachment #${mediaId.replace("media_", "")}]`);
        }

        const fileNodes = node.querySelectorAll ? node.querySelectorAll("mws-file-attachment, [data-e2e-file-attachment]") : [];
        for (const fn of fileNodes) {
          if (isElementHidden(fn, false)) continue;
          const fName = (fn.textContent || "").replace(/\s+/g, " ").trim() || "Attachment";
          mediaMarkers.push(`📎 [File Attachment: ${fName}]`);
        }

        // Extract clean message body while avoiding nested link-preview + inner text part duplication
        let bodyText = "";
        const textParts = node.querySelectorAll
          ? node.querySelectorAll("mws-text-message-part, [data-e2e-message-content], .text-msg")
          : [];
        if (textParts && textParts.length > 0) {
          const acceptedPartEls = [];
          const partChunks = [];
          for (const tp of textParts) {
            if (isElementHidden(tp, false)) continue;
            if (acceptedPartEls.some((prev) => isAncestorOf(prev, tp))) continue;
            acceptedPartEls.push(tp);
            const rendered = nodeToMarkdown(tp, 0, false).replace(/\s+/g, " ").trim();
            if (!rendered) continue;
            if (partChunks.some((existing) => existing === rendered || existing.includes(rendered))) continue;
            const subIdx = partChunks.findIndex((existing) => rendered.includes(existing));
            if (subIdx !== -1) {
              partChunks[subIdx] = rendered;
            } else {
              partChunks.push(rendered);
            }
          }
          bodyText = partChunks.join("\n").trim();
        } else if (typeof node.cloneNode === "function") {
          try {
            const clone = node.cloneNode(true);
            const stripEls = clone.querySelectorAll(
              'mws-absolute-timestamp, mws-relative-timestamp, time, [class*="timestamp"], button, [data-e2e-sender-name]'
            );
            for (const se of stripEls) se.remove();
            bodyText = nodeToMarkdown(clone, 0, false).replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
          } catch (_e) {
            bodyText = nodeToMarkdown(node, 0, false).trim();
          }
        } else {
          bodyText = nodeToMarkdown(node, 0, false).trim();
        }

        if (timestamp && bodyText) {
          bodyText = bodyText.replace(timestamp, "").trim();
        }

        const combinedBody = [bodyText, ...mediaMarkers].filter(Boolean).join(" ").trim();
        if (!combinedBody) continue;
        const timeTag = timestamp ? ` · ${timestamp}` : "";
        sectionLines.push(`**[${sender}${timeTag}]:** ${combinedBody}`);
      }

      // 4. Preserve visible compose controls inside the thread pane for assisted reply drafting (never auto-submits)
      const composeNodes = mainRoot.querySelectorAll('[contenteditable="true"], textarea');
      for (const comp of composeNodes) {
        if (isInSidebar(comp) || isElementHidden(comp, false)) continue;
        const renderedCompose = nodeToMarkdown(comp, 0, false).trim();
        if (renderedCompose) sectionLines.push(`\n${renderedCompose}`);
      }

      const roots = [mainRoot];
      const navEl = document.querySelector("nav, mws-conversations-list");
      if (navEl && !roots.includes(navEl)) roots.push(navEl);

      return {
        markdown: sectionLines.join("\n\n").trim(),
        roots,
      };
    } catch (_err) {
      return null;
    }
  };

  // 4. Identify best content root(s):
  // - If `cssSelector` is provided, scope strictly to visible matching elements (no body/overlay fallback).
  // - Otherwise handle messaging SPAs first, then prioritize job/article containers or `document.body`.
  let bodyMarkdown = "";
  const selectedContentRoots = [];
  let selectorMatchedCount = 0;
  let selectorNoMatch = false;
  let sidebarMarkdown = "";
  let messagingThread = null;

  if (cssSelector) {
    let matchedNodes;
    try {
      matchedNodes = querySelectorAllDeep(cssSelector, document, true);
    } catch (selErr) {
      if (isSubframe) {
        return {
          title: "",
          url: currentUrl,
          markdown: "",
          char_count: 0,
          truncated: false,
          is_subframe: true,
          has_form_controls: false,
          selector_matched: 0,
        };
      }
      return {
        title: document.title || "",
        url: currentUrl,
        markdown: "",
        char_count: 0,
        truncated: false,
        is_subframe: false,
        has_form_controls: false,
        selector_matched: 0,
        selector_error: `Invalid CSS selector '${cssSelector}': ${selErr && selErr.message ? selErr.message : String(selErr)}`,
      };
    }

    const acceptedMatches = [];
    const selectorParts = [];
    for (const m of matchedNodes || []) {
      if (!m || isElementHidden(m, false)) continue;
      // Deduplicate nested matches when an outer matched ancestor already covers a descendant match
      if (acceptedMatches.some((prev) => isAncestorOf(prev, m))) continue;
      acceptedMatches.push(m);
      selectedContentRoots.push(m);
      // Pass `skipBoilerplate = false` so explicit selectors targeting `<nav>`, `<footer>`, `<form>`, or `[role="dialog"]` extract cleanly
      const rendered = nodeToMarkdown(m, 0, false).trim();
      if (rendered) {
        selectorParts.push(rendered);
      }
    }
    selectorMatchedCount = acceptedMatches.length;
    bodyMarkdown = selectorParts.join("\n\n---\n\n").trim();
    if (!bodyMarkdown) {
      selectorNoMatch = true;
    }
  } else {
    sidebarMarkdown = extractConversationSidebarMarkdown();
    messagingThread = extractMessagingThreadMarkdown();

    if (messagingThread && messagingThread.markdown) {
      bodyMarkdown = [sidebarMarkdown, messagingThread.markdown].filter(Boolean).join("\n\n---\n\n").trim();
      selectedContentRoots.push(...messagingThread.roots);
    } else {
      const PRIORITY_SELECTORS = [
        ".jobs-description__content",
        ".jobs-box__html-content",
        "#job-details",
        '[data-testid="job-details"]',
        ".job-description",
        "#jobDescriptionText",
        '[role="main"]',
        "main",
        "article",
      ];

      for (const sel of PRIORITY_SELECTORS) {
        const matches = document.querySelectorAll(sel);
        if (matches && matches.length > 0) {
          const candidateParts = [];
          const candidateRoots = [];
          for (const m of matches) {
            if (!isElementHidden(m, false)) {
              const rendered = nodeToMarkdown(m, 0, true).trim();
              if (rendered.length > 120) {
                candidateParts.push(rendered);
                candidateRoots.push(m);
              }
            }
          }
          const joined = candidateParts.join("\n\n---\n\n").trim();
          if (joined.length >= 350) {
            bodyMarkdown = joined;
            selectedContentRoots.push(...candidateRoots);
            break;
          }
        }
      }

      // Fallback to full document.body (skipping nav/footer boilerplate first, then raw innerText if still tiny)
      if (bodyMarkdown.length < 350 && document.body) {
        bodyMarkdown = nodeToMarkdown(document.body, 0, true).trim();
        selectedContentRoots.length = 0;
        selectedContentRoots.push(document.body);
      }
      // Preserve rendered Markdown whenever `[ref=...]` controls or media markers were stamped so compact
      // <200-char forms, modals, icon toolbars, or media-only views never lose handles to raw `innerText`.
      if (bodyMarkdown.length < 200 && !(stampRefs && refCounter > 0) && mediaCounter === 0 && document.body) {
        bodyMarkdown = (document.body.innerText || document.body.textContent || "").trim();
        if (selectedContentRoots.length === 0) {
          selectedContentRoots.push(document.body);
        }
      }

      if (sidebarMarkdown) {
        bodyMarkdown = [sidebarMarkdown, bodyMarkdown].filter(Boolean).join("\n\n---\n\n").trim();
        const navEl = document.querySelector("nav, mws-conversations-list");
        if (navEl && !selectedContentRoots.includes(navEl)) {
          selectedContentRoots.push(navEl);
        }
      }
    }
  }

  // Normalize excessive blank lines
  const cleanMarkdown = bodyMarkdown
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  // Checks whether `candidateText` is already substantially present in `referenceText`
  // using normalized 5+-char unique token recall (universal, zero site-specific regexes).
  const isSubstantiallyCovered = (candidateText, referenceText) => {
    const normRef = (referenceText || "").toLowerCase().replace(/[^a-z0-9]+/g, " ");
    const normCand = (candidateText || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    if (!normCand) return true;
    // Fast substring hit when the leading 120 normalized characters match verbatim in referenceText
    if (normCand.length >= 60 && normRef.includes(normCand.slice(0, 120))) {
      return true;
    }
    const refWords = new Set(normRef.split(" ").filter((w) => w.length >= 5));
    const candWords = [];
    const seen = new Set();
    for (const w of normCand.split(" ")) {
      if (w.length >= 5 && !seen.has(w)) {
        seen.add(w);
        candWords.push(w);
        if (candWords.length >= 80) break;
      }
    }
    if (candWords.length === 0) return true;
    let hits = 0;
    for (const w of candWords) {
      if (refWords.has(w)) hits += 1;
    }
    return hits / candWords.length >= 0.55;
  };

  // 3C. Navigation, Collapsed Sidebar & App-Chrome Discovery (ONLY when `include_refs=True` and not messaging SPA)
  // Surfaces `<nav>`, `<aside>`, `<header>`, and CSS-styled sidebar/menu rails sitting outside `<main>`
  // (e.g. modern SPAs with zero semantic `<nav>`/`<button>` tags), plus compact unlabeled rail icons for `hover_ref`.
  const extractNavigationChromeMarkdown = (contentRoots) => {
    if (!stampRefs) return "";
    try {
      const CHROME_SELECTORS = [
        "nav",
        "aside",
        "header",
        '[role="navigation"]',
        '[role="menubar"]',
        '[role="menu"]',
        '[role="tablist"]',
        '[role="tree"]',
        '[class*="sidebar"]',
        '[class*="Sidebar"]',
        '[class*="sidenav"]',
        '[class*="side-menu"]',
        '[class*="side_menu"]',
        '[class*="sider"]',
        '[class*="Sider"]',
        '[class*="menu"]',
        '[class*="Menu"]',
        '[class*="nav"]',
        '[class*="Nav"]',
        '[class*="rail"]',
      ];
      const candidates = [];
      const seenCandidates = new Set();
      for (const sel of CHROME_SELECTORS) {
        try {
          for (const el of querySelectorAllDeep(sel, document)) {
            if (el && !seenCandidates.has(el)) {
              seenCandidates.add(el);
              candidates.push(el);
            }
          }
        } catch (_e) {}
      }

      const acceptedRoots = [];
      const navLines = [];
      const seenElements = new Set();
      const seenHrefLabel = new Set();
      let unlabeledIconCount = 0;

      for (const rootEl of candidates) {
        if (!rootEl || rootEl.nodeType !== Node.ELEMENT_NODE) continue;
        if (isElementHidden(rootEl, false)) continue;
        const rTag = (rootEl.tagName || "").toUpperCase();
        if (rTag === "BODY" || rTag === "HTML" || rTag === "MAIN" || rTag === "FOOTER") continue;
        // Skip privacy/cookie banners and elements inside content roots (except explicit `<nav>`/`<aside>`/`<header>`)
        const rMeta = `${(rootEl.className || "").toString()} ${rootEl.id || ""} ${(rootEl.getAttribute && rootEl.getAttribute("aria-label")) || ""}`;
        if (/cookie|consent|gdpr|onetrust/i.test(rMeta)) continue;
        // Never treat a page shell wrapping `<main>` as a sidebar chrome container
        if (contentRoots.some((cr) => rootEl === cr || isAncestorOf(rootEl, cr))) continue;
        const insideNonBodyRoot = contentRoots.some((cr) => cr !== document.body && isAncestorOf(cr, rootEl));
        const isExplicitNavLandmark = rTag === "NAV" || rTag === "ASIDE" || rTag === "HEADER";
        if (insideNonBodyRoot && !isExplicitNavLandmark) continue;
        if (acceptedRoots.some((prev) => isAncestorOf(prev, rootEl))) continue;
        // Skip large dashboard wrappers whose class happens to include `nav` or `menu`
        const rawTxtLen = (rootEl.textContent || "").trim().length;
        if (!isExplicitNavLandmark && rawTxtLen > 3000) continue;

        acceptedRoots.push(rootEl);

        const visitChrome = (node) => {
          if (!node || node.nodeType !== Node.ELEMENT_NODE || navLines.length >= 80) return;
          if (isElementHidden(node, false)) return;
          if (seenElements.has(node)) return;
          // Skip controls already stamped inline in `cleanMarkdown` to prevent duplicate nav entries
          if (node.getAttribute && node.getAttribute("data-nexus-ref")) return;
          const nTag = (node.tagName || "").toUpperCase();
          if (SKIP_TAGS.has(nTag)) return;

          // Case 1: `<a>` navigation link inside chrome container
          if (nTag === "A") {
            const label = extractControlLabel(node, true);
            const rawHref = node.href || (node.getAttribute && node.getAttribute("href")) || "";
            const resolvedHref = resolveAbsoluteHttpUrl(rawHref);
            if (label && label.length <= 80 && !isControlDisabled(node) && !isBlockedClickElement(node)) {
              const dedupeKey = `${resolvedHref}|${label.toLowerCase()}`;
              if (!seenHrefLabel.has(dedupeKey)) {
                seenHrefLabel.add(dedupeKey);
                seenElements.add(node);
                const refId = assignFormRef(node);
                if (resolvedHref) {
                  navLines.push(`- [${label}](${resolvedHref}) \`[ref=${refId}]\``);
                } else {
                  navLines.push(`- \`[Link: ${label}, ref=${refId}]\``);
                }
              }
              return;
            }
          }

          // Case 2: Semantic or non-semantic clickable item inside chrome container
          const chromeCtx = { inChrome: true, inMenu: true, inTabs: false, inPagination: false };
          const spec = classifyInteractiveElement(node, chromeCtx);
          if (spec) {
            const label = extractControlLabel(node, true);
            if (label && label.length <= 80) {
              const dedupeKey = `btn|${spec.kind}|${label.toLowerCase()}`;
              if (!seenHrefLabel.has(dedupeKey)) {
                seenHrefLabel.add(dedupeKey);
                seenElements.add(node);
                const refId = assignFormRef(node);
                navLines.push(`- \`[${spec.kind}: ${label}${spec.stateSuffix}, ref=${refId}]\``);
              }
              return;
            }
          }

          // Case 3: Collapsed icon-only rail item (no visible text or tooltip attrs, compact box, clickable pointer)
          if (
            unlabeledIconCount < 20 &&
            (nTag === "DIV" || nTag === "SPAN" || nTag === "LI" || nTag === "BUTTON" || nTag === "A") &&
            hasPointerCursor(node) &&
            !isControlDisabled(node) &&
            !isBlockedClickElement(node)
          ) {
            const labelCheck = extractControlLabel(node, true);
            const hasIconChild =
              typeof node.querySelector === "function" &&
              Boolean(node.querySelector("svg, img, i"));
            let isCompact = true;
            if (typeof node.getBoundingClientRect === "function") {
              try {
                const rect = node.getBoundingClientRect();
                isCompact = Boolean(rect && rect.width > 0 && rect.width <= 100 && rect.height > 0 && rect.height <= 100);
              } catch (_e) {}
            }
            const hasInteractiveChild =
              typeof node.querySelectorAll === "function" &&
              node.querySelectorAll(INTERACTIVE_DESCENDANT_SELECTOR).length > 0;
            if (!labelCheck && hasIconChild && isCompact && !hasInteractiveChild) {
              unlabeledIconCount += 1;
              seenElements.add(node);
              const refId = assignFormRef(node);
              navLines.push(`- \`[IconNav: (unlabeled icon — use hover_ref to inspect), ref=${refId}]\``);
              return;
            }
          }

          const chromeSr = getOpenOrClosedShadowRoot(node);
          if (chromeSr && chromeSr.childNodes) {
            for (const sc of chromeSr.childNodes) visitChrome(sc);
          }
          if (node.children) {
            for (const child of node.children) visitChrome(child);
          }
        };

        visitChrome(rootEl);
      }

      if (navLines.length === 0) return "";
      const overflow = navLines.length >= 80 ? "\n- *(capped at 80 controls; pass `selector` to inspect deeper menus)*" : "";
      return `## Navigation & Sidebar Controls\n\n${navLines.join("\n")}${overflow}`;
    } catch (_err) {
      return "";
    }
  };

  // 5. Active Overlay / Chat / Portal Modal & Hover-Flyout Menu Extraction Pass
  // Captures expanded floating chat windows (e.g. LinkedIn InMail/messaging overlay), semantic
  // ARIA/native dialogs, non-ARIA framework portals (e.g. Luma lux-modal, Radix, Tailwind fixed
  // portals), mounted hover-flyout menus/popovers (`position: absolute` or `fixed` portals), and
  // sibling <form> containers rendered outside the selected content root.
  const extractActiveOverlaysMarkdown = () => {
    try {
      const chatBlocks = [];
      const modalBlocks = [];
      const menuBlocks = [];
      const processedElements = new Set();

      // Collect candidates in strict priority order:
      // 1. Chat overlays -> 2. Semantic dialogs -> 3. Non-ARIA portals/fixed siblings -> 4. Hover-flyout menus/popovers -> 5. Standalone forms
      const candidates = [];
      const pushSelectorMatches = (sel, kind) => {
        try {
          const matches = querySelectorAllDeep(sel, document);
          for (const el of matches) {
            candidates.push({ el, kind });
          }
        } catch (_e) {}
      };

      const CHAT_SELECTORS = [
        "aside.msg-overlay-container .msg-overlay-conversation-bubble--is-expanded",
        ".msg-overlay-conversation-bubble--is-expanded",
        "aside.msg-overlay-container .msg-overlay-conversation-bubble:not(.msg-overlay-conversation-bubble--is-minimized)",
        '[data-testid*="chat-window"]',
        '[data-testid*="conversation-overlay"]',
        '[data-testid*="chat-overlay"]',
        '.chat-window:not([hidden])',
        '.chat-overlay:not([hidden])',
      ];
      for (const sel of CHAT_SELECTORS) pushSelectorMatches(sel, "chat");

      const DIALOG_SELECTORS = [
        '[role="dialog"]:not([aria-hidden="true"])',
        '[role="alertdialog"]:not([aria-hidden="true"])',
        '[aria-modal="true"]:not([aria-hidden="true"])',
        "dialog[open]",
      ];
      for (const sel of DIALOG_SELECTORS) pushSelectorMatches(sel, "dialog");

      const PORTAL_SELECTORS = [
        '[class*="modal"]:not([hidden])',
        '[class*="Modal"]:not([hidden])',
        '[class*="lightbox"]:not([hidden])',
        '[class*="Lightbox"]:not([hidden])',
        '[class*="dialog"]:not([hidden])',
        '[class*="Dialog"]:not([hidden])',
        '[class*="drawer"]:not([hidden])',
        '[class*="Drawer"]:not([hidden])',
        '[class*="sheet"]:not([hidden])',
        '[class*="Sheet"]:not([hidden])',
        '[class*="overlay"]:not([hidden])',
        '[class*="Overlay"]:not([hidden])',
        '[data-testid*="modal"]',
        '[data-testid*="Modal"]',
        '[data-testid*="lightbox"]',
        '[data-testid*="dialog"]',
        '[data-testid*="Dialog"]',
        "[data-radix-portal]",
        "[data-floating-ui-portal]",
        "[data-portal]",
      ];
      for (const sel of PORTAL_SELECTORS) pushSelectorMatches(sel, "portal");

      // Hover-flyout submenus, dropdown popovers, and tooltips rendered outside `<main>`
      const MENU_SELECTORS = [
        '[role="menu"]:not([aria-hidden="true"])',
        '[role="listbox"]:not([aria-hidden="true"])',
        '[role="tooltip"]:not([aria-hidden="true"])',
        '[class*="submenu"]:not([hidden])',
        '[class*="Submenu"]:not([hidden])',
        '[class*="popover"]:not([hidden])',
        '[class*="Popover"]:not([hidden])',
        '[class*="flyout"]:not([hidden])',
        '[class*="Flyout"]:not([hidden])',
        '[class*="dropdown"]:not([hidden])',
        '[class*="Dropdown"]:not([hidden])',
        '[class*="popup"]:not([hidden])',
        '[class*="Popup"]:not([hidden])',
      ];
      for (const sel of MENU_SELECTORS) pushSelectorMatches(sel, "menu");

      // Scan direct children of <body>, #__next, #root, and #app for CSS-in-JS portals with hashed class names
      const portalParents = [document.body];
      for (const rootSel of ["#__next", "#root", "#app"]) {
        try {
          const rEl = document.querySelector(rootSel);
          if (rEl) portalParents.push(rEl);
        } catch (_e) {}
      }
      for (const p of portalParents) {
        if (p && p.children) {
          for (const child of p.children) {
            if (child && child.nodeType === Node.ELEMENT_NODE) {
              candidates.push({ el: child, kind: "portal" });
            }
          }
        }
      }

      pushSelectorMatches("form:not([hidden])", "form");

      for (const candidate of candidates) {
        const el = candidate.el;
        const kind = candidate.kind;
        if (!el || el.nodeType !== Node.ELEMENT_NODE) continue;
        if (processedElements.has(el)) continue;

        // Skip hidden elements (display: none, visibility: hidden, opacity: 0, hidden attr)
        if (isElementHidden(el, false)) continue;

        // Skip collapsed or minimized elements
        const classStr = (el.className || "").toString().toLowerCase();
        if (classStr.includes("minimized") || classStr.includes("collapsed")) continue;
        if (el.getAttribute("aria-expanded") === "false") continue;

        // Filter out structural page shells and navigation landmarks
        const tag = el.tagName.toUpperCase();
        if (tag === "BODY" || tag === "MAIN" || tag === "HTML" || tag === "NAV" || tag === "HEADER" || tag === "FOOTER") {
          continue;
        }

        const ariaLabel = (el.getAttribute("aria-label") || "").toLowerCase();
        const idStr = (el.id || "").toLowerCase();

        // Check if element is a cookie consent / privacy modal
        if (
          /cookie|consent|gdpr|onetrust|privacy-modal|cookie-banner|consent-banner/i.test(
            `${classStr} ${idStr} ${ariaLabel}`
          )
        ) {
          continue;
        }

        // Bidirectional deduplication: skip if el is inside a processed element OR wraps a processed element
        let hasHierarchyConflict = false;
        for (const prev of processedElements) {
          if (isAncestorOf(prev, el) || isAncestorOf(el, prev)) {
            hasHierarchyConflict = true;
            break;
          }
        }
        if (hasHierarchyConflict) continue;

        const controlsCount = getVisibleFormControls(el).length;
        const isInsideSelectedRoot = selectedContentRoots.some((r) => isAncestorOf(r, el));
        let isFixed = false;
        let isAbsolute = false;

        if (kind === "portal" || kind === "form" || kind === "menu") {
          // Dedicated chat selectors own chat containers so minimized chat docks are never re-parsed as forms
          if (classStr.includes("msg-overlay-container") || classStr.includes("chat-window") || classStr.includes("chat-overlay")) {
            continue;
          }
          // Never treat a selected content root or an app wrapper containing a selected content root as a modal/menu
          if (selectedContentRoots.includes(el) || selectedContentRoots.some((r) => isAncestorOf(el, r))) {
            continue;
          }

          try {
            const pos = window.getComputedStyle(el).position;
            isFixed = pos === "fixed";
            isAbsolute = pos === "absolute";
          } catch (_e) {}

          if (kind === "form") {
            if (isInsideSelectedRoot) continue;
          } else if (kind === "menu") {
            const mRole = (el.getAttribute("role") || "").toLowerCase();
            const isAriaMenu = mRole === "menu" || mRole === "listbox" || mRole === "tooltip";
            // Only extract mounted flyout portals rendered outside the selected content root or floating fixed/absolute
            if (isInsideSelectedRoot && !isFixed && !isAbsolute && !isAriaMenu) continue;
            if (!isAriaMenu && !isFixed && !isAbsolute) continue;
          } else {
            if (isInsideSelectedRoot && !isFixed) continue;
            if (typeof el.getBoundingClientRect === "function") {
              try {
                const rect = el.getBoundingClientRect();
                if (rect.width < 120 || rect.height < 60) continue;
              } catch (_e) {}
            }
            const testIdStr = (el.getAttribute("data-testid") || "").toLowerCase();
            const hasModalSignal =
              isFixed ||
              controlsCount > 0 ||
              /(?:modal|lightbox|dialog|drawer|sheet|portal)/i.test(`${classStr} ${idStr} ${testIdStr}`);
            if (!hasModalSignal) continue;
          }
        }

        // Step B probe: identify true chat threads without letting form validation errors trigger chat mode
        const MESSAGE_SELECTORS = [
          ".msg-s-event-listitem",
          ".msg-s-message-list__event",
          "[data-event-urn]",
          ".msg-s-message-group",
          ".chat-message",
          ".message-item",
          '[data-testid*="chat-message"]',
          '[data-testid*="message-item"]',
          '[data-testid*="message-bubble"]',
          '[data-testid*="dm-message"]',
          '[class*="message-bubble"]',
          '[class*="chat-bubble"]',
        ];

        let messageElements = [];
        if (kind === "chat" || controlsCount < 2) {
          for (const mSel of MESSAGE_SELECTORS) {
            try {
              const found = querySelectorAllDeep(mSel, el);
              if (found && found.length > 0) {
                messageElements = found;
                break;
              }
            } catch (_e) {}
          }
        }

        const isChatOverlay = kind === "chat" || (kind !== "menu" && controlsCount < 2 && messageElements.length > 0);

        if (isChatOverlay) {
          processedElements.add(el);

          // Step A: Extract Conversation Participant / Title
          let participant = "";
          const TITLE_SELECTORS = [
            "header .msg-overlay-bubble-header__title",
            ".msg-overlay-bubble-header__title",
            ".msg-overlay-bubble-header__details h2",
            "header h2",
            "header [role='heading']",
            ".msg-conversation-card__participant-names",
            "[data-control-name='overlay.open_thread']",
            "header a[href*='/in/']",
            "[role='heading']",
            "h1, h2, h3, h4",
            "[class*='participant-name']",
            "[class*='user-name']",
            "[class*='chat-title']",
          ];

          for (const tSel of TITLE_SELECTORS) {
            try {
              const titleEl = el.querySelector(tSel);
              if (titleEl && !isElementHidden(titleEl, false)) {
                const rawTitle = (titleEl.textContent || "").trim();
                if (rawTitle) {
                  participant = rawTitle;
                  break;
                }
              }
            } catch (_e) {}
          }

          if (!participant) {
            participant = (el.getAttribute("aria-label") || "").trim();
          }

          // Clean status artifacts from participant name (e.g. "Active now", "Status is reachable", "1st degree")
          participant = participant
            .replace(/(?:Status is reachable|Status is active|Active now|Available on mobile|Available on desktop)/gi, "")
            .replace(/,\s*\d+(?:st|nd|rd|th)?\s*(?:degree)?(?:\s+connection)?/gi, "")
            .replace(/^Conversation with\s+/i, "")
            .replace(/\s+/g, " ")
            .trim();

          if (participant.includes("\n")) {
            participant = participant.split("\n")[0].trim();
          }

          if (!participant) {
            participant = "Conversation Participant";
          }

          const messages = [];
          let lastSender = participant;
          let lastTimestamp = "";

          if (messageElements.length > 0) {
            for (const mEl of messageElements) {
              if (isElementHidden(mEl, false)) continue;

              // 1. Resolve Sender
              let sender = "";
              const SENDER_SELECTORS = [
                ".msg-s-message-group__name",
                ".msg-s-event-listitem__name",
                "a.msg-s-event-listitem__link",
                ".msg-s-message-group__profile-link",
                "[class*='sender-name']",
                "[class*='author-name']",
                "[class*='sender']",
              ];

              for (const sSel of SENDER_SELECTORS) {
                const sEl = mEl.querySelector(sSel) || mEl.closest(".msg-s-message-group, [class*='message-group']")?.querySelector(sSel);
                if (sEl) {
                  const sText = (sEl.textContent || "").trim();
                  if (sText) {
                    sender = sText;
                    break;
                  }
                }
              }

              // Check if message belongs to the current user (viewer/me)
              const mClass = (mEl.className || "").toString().toLowerCase();
              const groupEl = mEl.closest(".msg-s-message-group, [class*='message-group']");
              const gClass = groupEl ? (groupEl.className || "").toString().toLowerCase() : "";
              const isViewer =
                mClass.includes("--me") ||
                mClass.includes("--viewer") ||
                gClass.includes("--me") ||
                gClass.includes("--viewer");

              if (!sender) {
                if (isViewer) {
                  sender = "You";
                } else if (lastSender) {
                  sender = lastSender;
                } else {
                  sender = participant;
                }
              } else {
                lastSender = sender;
              }

              // Clean sender text
              sender = sender.replace(/\s+/g, " ").trim();
              if (sender.includes("\n")) sender = sender.split("\n")[0].trim();

              // 2. Resolve Timestamp
              let timestamp = "";
              const timeEl =
                mEl.querySelector("time, .msg-s-event-listitem__timestamp, .msg-s-message-group__timestamp, [class*='timestamp'], [class*='time']") ||
                groupEl?.querySelector("time, .msg-s-message-group__timestamp, [class*='timestamp']");

              if (timeEl) {
                timestamp = (timeEl.textContent || timeEl.getAttribute("datetime") || "").replace(/\s+/g, " ").trim();
                if (timestamp) {
                  lastTimestamp = timestamp;
                }
              }
              if (!timestamp && lastTimestamp) {
                timestamp = lastTimestamp;
              }

              // 3. Resolve Subject (for InMail messages)
              let subjectPrefix = "";
              const subjEl = mEl.querySelector(".msg-s-event-listitem__subject, [class*='subject']");
              if (subjEl) {
                const sTxt = (subjEl.textContent || "").replace(/\s+/g, " ").trim();
                if (sTxt) subjectPrefix = `**Subject:** ${sTxt}\n\n`;
              }

              // 4. Resolve Body: Check if mEl contains multiple message bodies (e.g. if grouped)
              const bodyElements = mEl.querySelectorAll(
                ".msg-s-event-listitem__body, .msg-s-message-bubble__content, p.msg-s-event-listitem__body"
              );

              const bodies = bodyElements.length > 0 ? Array.from(bodyElements) : [mEl];

              for (const bEl of bodies) {
                let bodyText = "";
                if (bEl !== mEl) {
                  bodyText = nodeToMarkdown(bEl, 0, false).trim();
                } else {
                  try {
                    const clone = mEl.cloneNode(true);
                    const toRemove = clone.querySelectorAll(
                      "time, [class*='sender'], [class*='timestamp'], [class*='author'], [class*='meta'], header, button"
                    );
                    for (const r of toRemove) r.remove();
                    bodyText = nodeToMarkdown(clone, 0, false).trim();
                  } catch (_e) {
                    bodyText = nodeToMarkdown(mEl, 0, false).trim();
                  }
                }

                bodyText = bodyText
                  .replace(/[ \t]+\n/g, "\n")
                  .replace(/\n{3,}/g, "\n\n")
                  .trim();

                if (!bodyText) continue;

                const fullMessageText = subjectPrefix ? `${subjectPrefix}${bodyText}` : bodyText;
                subjectPrefix = "";

                const quotedBody = fullMessageText
                  .split("\n")
                  .map((line) => (line.trim() ? `> ${line}` : ">"))
                  .join("\n");

                const timeStr = timestamp ? ` (${timestamp})` : "";
                messages.push(`- **Sender:** ${sender}${timeStr}\n${quotedBody}`);
              }
            }
          } else {
            const rawChatContent = nodeToMarkdown(el, 0, false).trim();
            if (rawChatContent && rawChatContent.length > 30) {
              const quotedBody = rawChatContent
                .split("\n")
                .map((line) => (line.trim() ? `> ${line}` : ">"))
                .join("\n");
              messages.push(`- **Sender:** ${participant}\n${quotedBody}`);
            }
          }

          if (messages.length > 0) {
            chatBlocks.push(`### ${participant}\n${messages.join("\n\n")}`);
          }
        } else if (kind === "menu") {
          const rawMenuContent = nodeToMarkdown(el, 0, false)
            .replace(/[ \t]+\n/g, "\n")
            .replace(/\n{3,}/g, "\n\n")
            .trim();
          if (!rawMenuContent || rawMenuContent.length < 2) continue;
          const mRole = (el.getAttribute("role") || "").toLowerCase();
          if (mRole !== "menu" && mRole !== "listbox" && mRole !== "tooltip" && isSubstantiallyCovered(rawMenuContent, cleanMarkdown)) {
            continue;
          }
          processedElements.add(el);
          const menuTitle =
            (el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim() ||
            (mRole === "tooltip" ? "Active Tooltip" : "Active Submenu / Popover");
          menuBlocks.push(`### ${menuTitle}\n\n${rawMenuContent}`);
        } else {
          // Non-chat modal / dialog / lightbox / portal / form extraction: render directly as structured Markdown
          const rawContent = nodeToMarkdown(el, 0, false)
            .replace(/[ \t]+\n/g, "\n")
            .replace(/\n{3,}/g, "\n\n")
            .trim();
          const hasControls = controlsCount > 0;
          const hasMedia =
            /\[(?:Image|Video|Audio)\s*(?:#|\`)/.test(rawContent) ||
            /\[Embedded\s+(?:IFRAME|EMBED|OBJECT)/i.test(rawContent) ||
            Boolean(querySelectorAllDeep("[data-nexus-media-id]", el).length > 0);
          if (!rawContent || (rawContent.length < 20 && !hasControls && !hasMedia)) continue;

          if (kind === "portal" || kind === "form") {
            if (!hasControls && !hasMedia && isSubstantiallyCovered(rawContent, cleanMarkdown)) continue;
            // Preserve portal/form modals whose interactive controls are NOT all already stamped in `cleanMarkdown`
            // (prevents innerText fallbacks from masking active modal forms inside `<body aria-hidden>` or portals).
            const hasUnstampedModalControls =
              hasControls &&
              rawContent.includes("ref=") &&
              !getVisibleFormControls(el).every((c) => Boolean(c.getAttribute && c.getAttribute("data-nexus-ref")));
            // Allow fixed form portals inside a document.body fallback to be promoted when long pages risk truncation
            const protectFromTruncation = isFixed && (hasControls || hasMedia) && cleanMarkdown.length > charBudget * 0.7;
            if (
              isInsideSelectedRoot &&
              !hasMedia &&
              !hasUnstampedModalControls &&
              isSubstantiallyCovered(rawContent, cleanMarkdown) &&
              !protectFromTruncation
            ) {
              continue;
            }
          }

          processedElements.add(el);

          let modalTitle = "";
          const MODAL_TITLE_SELECTORS = ["h1", "h2", "h3", "h4", '[role="heading"]'];
          for (const tSel of MODAL_TITLE_SELECTORS) {
            try {
              const tEl = querySelectorAllDeep(tSel, el)[0] || null;
              if (tEl && !isElementHidden(tEl, false)) {
                const txt = (tEl.textContent || "").replace(/\s+/g, " ").trim();
                if (txt) {
                  modalTitle = txt;
                  break;
                }
              }
            } catch (_e) {}
          }
          if (!modalTitle) {
            modalTitle = (el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
          }
          if (!modalTitle) {
            modalTitle = "Active Modal";
          }

          modalBlocks.push(`### ${modalTitle}\n\n${rawContent}`);
        }
      }

      return {
        modalMarkdown:
          modalBlocks.length > 0 ? `---\n## Active Modal / Dialog\n\n${modalBlocks.join("\n\n")}` : "",
        chatMarkdown:
          chatBlocks.length > 0 ? `---\n## Active Chat & Floating Overlays\n\n${chatBlocks.join("\n\n")}` : "",
        menuMarkdown:
          menuBlocks.length > 0 ? `---\n## Active Menus & Popovers\n\n${menuBlocks.join("\n\n")}` : "",
      };
    } catch (_err) {
      return { modalMarkdown: "", chatMarkdown: "", menuMarkdown: "" };
    }
  };

  // Slices extracted Markdown by ATX heading section or matching lines/GFM table rows before budget truncation
  const sliceMarkdownByTextFilter = (markdownText, filterQuery) => {
    const lines = String(markdownText || "").split("\n");
    const headings = [];
    let inFence = false;
    let fenceChar = "";
    let fenceLen = 0;

    // Parse ATX headings while ignoring `#` lines inside CommonMark fenced code blocks
    for (let idx = 0; idx < lines.length; idx += 1) {
      const line = lines[idx];
      if (!inFence) {
        const openMatch = line.match(/^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)$/);
        if (openMatch) {
          const seq = openMatch[1];
          const info = openMatch[2] || "";
          if (!(seq[0] === "`" && info.includes("`"))) {
            inFence = true;
            fenceChar = seq[0];
            fenceLen = seq.length;
            continue;
          }
        }
        const hMatch = line.match(/^(#{1,6})\s+(.+?)\s*$/);
        if (hMatch) {
          headings.push({
            lineIdx: idx,
            level: hMatch[1].length,
            text: hMatch[2].trim(),
            rawLine: line,
          });
        }
      } else {
        const closeRe = new RegExp(`^[ \\t]{0,3}${fenceChar}{${fenceLen},}[ \\t]*$`);
        if (closeRe.test(line)) {
          inFence = false;
        }
      }
    }

    const needle = String(filterQuery || "").trim().toLowerCase();
    const headingNeedle = needle.replace(/^#{1,6}\s*/, "").trim();

    // Pass A: Match ATX heading sections (slice from matched heading until next heading with level <= matchLevel)
    const matchedHeadings = headings.filter(
      (h) => (headingNeedle && h.text.toLowerCase().includes(headingNeedle)) || h.rawLine.toLowerCase().includes(needle)
    );
    if (matchedHeadings.length > 0) {
      const spans = [];
      for (const mh of matchedHeadings) {
        if (spans.some((sp) => mh.lineIdx >= sp.start && mh.lineIdx < sp.end)) {
          continue;
        }
        let endIdx = lines.length;
        for (const nextH of headings) {
          if (nextH.lineIdx > mh.lineIdx && nextH.level <= mh.level) {
            endIdx = nextH.lineIdx;
            break;
          }
        }
        spans.push({ start: mh.lineIdx, end: endIdx });
      }
      return spans
        .map((sp) => lines.slice(sp.start, sp.end).join("\n").trim())
        .filter(Boolean)
        .join("\n\n---\n\n");
    }

    // Pass B: Line & GFM table-row fallback when no heading matched
    const matchLineIndices = [];
    for (let i = 0; i < lines.length; i += 1) {
      if (lines[i].toLowerCase().includes(needle)) {
        matchLineIndices.push(i);
      }
    }

    if (matchLineIndices.length > 0) {
      const isTableRow = (ln) => ln.trimStart().startsWith("|");
      const isTableSep = (ln) => /^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$/.test(ln);
      const windows = [];
      const tableChunks = new Map();

      for (const idx of matchLineIndices) {
        if (isTableRow(lines[idx])) {
          let tStart = idx;
          while (tStart > 0 && isTableRow(lines[tStart - 1])) tStart -= 1;
          let tEnd = idx;
          while (tEnd + 1 < lines.length && isTableRow(lines[tEnd + 1])) tEnd += 1;

          if (!tableChunks.has(tStart)) {
            let enclosingH = "";
            for (const h of headings) {
              if (h.lineIdx < tStart) enclosingH = h.rawLine;
              else break;
            }
            const headerRows = [];
            if (tStart + 1 <= tEnd && isTableSep(lines[tStart + 1])) {
              headerRows.push(lines[tStart], lines[tStart + 1]);
            }
            tableChunks.set(tStart, {
              start: tStart,
              heading: enclosingH,
              headerRows,
              matchedRows: new Set(),
            });
          }
          const tbl = tableChunks.get(tStart);
          tbl.matchedRows.add(idx);
        } else {
          const wStart = Math.max(0, idx - 1);
          const wEnd = Math.min(lines.length - 1, idx + 1);
          const prev = windows[windows.length - 1];
          if (prev && wStart <= prev.end + 1) {
            prev.end = Math.max(prev.end, wEnd);
          } else {
            windows.push({ start: wStart, end: wEnd });
          }
        }
      }

      // Merge table chunks and non-table windows in original document order
      const orderedBlocks = [];
      for (const tbl of tableChunks.values()) {
        const rowLines = Array.from(tbl.matchedRows)
          .sort((a, b) => a - b)
          .filter((rIdx) => !(tbl.headerRows.length === 2 && (rIdx === tbl.start || rIdx === tbl.start + 1)))
          .map((rIdx) => lines[rIdx]);
        const parts = [];
        if (tbl.heading) parts.push(tbl.heading, "");
        if (tbl.headerRows.length > 0) parts.push(...tbl.headerRows);
        parts.push(...rowLines);
        orderedBlocks.push({ sortKey: tbl.start, text: parts.join("\n").trim() });
      }
      for (const win of windows) {
        let enclosingH = "";
        for (const h of headings) {
          if (h.lineIdx < win.start) enclosingH = h.rawLine;
          else if (h.lineIdx >= win.start && h.lineIdx <= win.end) {
            enclosingH = "";
            break;
          } else {
            break;
          }
        }
        const sliceTxt = lines.slice(win.start, win.end + 1).join("\n").trim();
        const combined = enclosingH ? `${enclosingH}\n\n${sliceTxt}` : sliceTxt;
        orderedBlocks.push({ sortKey: win.start, text: combined });
      }
      orderedBlocks.sort((a, b) => a.sortKey - b.sortKey);
      return orderedBlocks
        .map((b) => b.text)
        .filter(Boolean)
        .join("\n\n...\n\n");
    }

    // Pass C: Zero-match diagnostic listing available page headings so callers can refine immediately
    const availList =
      headings.length > 0
        ? headings
            .slice(0, 15)
            .map((h) => `${"#".repeat(h.level)} ${h.text}`)
            .join(" | ")
        : "none";
    return `*(No sections or lines matched text_filter \`${filterQuery}\` in ${markdownText.length} chars. Available headings: ${availList})*`;
  };

  let fullText = "";
  let baseText = "";
  let activeOverlayText = "";
  let unfilteredCharCount = null;
  if (cssSelector) {
    fullText = selectorNoMatch
      ? isSubframe
        ? ""
        : `*(No visible elements matched CSS selector \`${cssSelector}\`)*`
      : cleanMarkdown;
  } else {
    const { modalMarkdown, chatMarkdown, menuMarkdown } = extractActiveOverlaysMarkdown();
    const navChromeMarkdown =
      stampRefs && !messagingThread && !sidebarMarkdown
        ? extractNavigationChromeMarkdown(selectedContentRoots)
        : "";

    // Detect top-level Chrome PDF viewer tabs (where `document.contentType === "application/pdf"` has minimal DOM)
    if (!isSubframe && (document.contentType === "application/pdf" || (PDF_URL_RE.test(currentUrl) && cleanMarkdown.length < 120))) {
      recordEmbeddedDocument(null, "document", currentUrl, "application/pdf", document.title || "");
    }

    const embeddedLines = [];
    for (const docItem of embeddedDocuments) {
      const displayUrl = /^data:/i.test(docItem.url) ? "(embedded data URI PDF)" : docItem.url;
      const mimeNote = docItem.mime_type ? ` \`${docItem.mime_type}\`` : "";
      const titleNote = docItem.title ? ` — ${docItem.title}` : "";
      const captureNote = docItem.media_id
        ? ` *(media_id: \`${docItem.media_id}\` — pass \`save_media=True\` to capture)*`
        : docItem.is_pdf_like
        ? " *(pass `save_media=True` to attempt read-only PDF capture)*"
        : "";
      embeddedLines.push(`- **${docItem.kind.toUpperCase()}**${mimeNote}${titleNote}: \`${displayUrl}\`${captureNote}`);
    }
    for (const dl of downloadLinks) {
      const fnameNote = dl.filename ? ` *(download: ${dl.filename})*` : "";
      const refNote = dl.ref_id ? ` \`[ref=${dl.ref_id}]\`` : "";
      embeddedLines.push(`- **Download:** [${dl.label}](${dl.url})${fnameNote}${refNote}`);
    }
    const embeddedDocsMarkdown =
      embeddedLines.length > 0 ? `## Embedded Documents & Viewers\n\n${embeddedLines.join("\n")}` : "";

    // 6. Universal Coverage Deduplication, Budget Protection & Section Assembly
    // Prioritize `navChromeMarkdown` (only when `include_refs=True`) and `embeddedDocsMarkdown` before `cleanMarkdown`
    // so long dashboards never truncate away sidebar menus, `Expand` toggles, or opaque `/view-document/` viewers.
    const baseSections = [];
    if (siteName) baseSections.push(`**Site:** ${siteName}`);
    if (embeddedDocsMarkdown) baseSections.push(embeddedDocsMarkdown);
    if (navChromeMarkdown) baseSections.push(navChromeMarkdown);
    if (cleanMarkdown) baseSections.push(cleanMarkdown);

    // Track cumulative reference text so accepting JSON-LD also suppresses duplicate metaDescription
    let coverageRef = cleanMarkdown;
    const isSparseDom = cleanMarkdown.length < 300;

    for (const entry of jsonLdEntries) {
      const compareTarget = entry.descText || entry.fullText;
      const neededForSparse = isSparseDom && !isSubstantiallyCovered(compareTarget, coverageRef);
      const missingSubstantialDesc = entry.descText.length >= 150 && !isSubstantiallyCovered(entry.descText, coverageRef);
      if (neededForSparse || missingSubstantialDesc) {
        baseSections.push(entry.block);
        coverageRef = `${coverageRef}\n\n${entry.block}`;
      }
    }

    if (metaDescription) {
      const neededMetaForSparse = isSparseDom && !isSubstantiallyCovered(metaDescription, coverageRef);
      const missingSubstantialMeta = metaDescription.length >= 150 && !isSubstantiallyCovered(metaDescription, coverageRef);
      if (neededMetaForSparse || missingSubstantialMeta) {
        baseSections.push(`**Meta Description:** ${metaDescription}`);
      }
    }

    const overlaySections = [];
    if (menuMarkdown) overlaySections.push(menuMarkdown);
    if (modalMarkdown) overlaySections.push(modalMarkdown);
    if (chatMarkdown) overlaySections.push(chatMarkdown);

    baseText = baseSections.filter(Boolean).join("\n\n");
    activeOverlayText = overlaySections.filter(Boolean).join("\n\n");
    fullText = [baseText, activeOverlayText].filter(Boolean).join("\n\n");
  }

  // Apply `textFilter` BEFORE truncation so late sections on dense pages survive `charBudget`
  if (rawTextFilter && !selectorNoMatch && fullText) {
    unfilteredCharCount = fullText.length;
    fullText = sliceMarkdownByTextFilter(fullText, rawTextFilter);
  }

  const truncated = fullText.length > charBudget;
  let finalMarkdown = fullText;
  if (truncated) {
    if (!cssSelector && !rawTextFilter && activeOverlayText) {
      // Reserve up to 60% of charBudget (or unused base space) so active forms/overlays survive truncation
      const overlayBudget = Math.min(
        activeOverlayText.length,
        Math.max(Math.floor(charBudget * 0.6), charBudget - Math.min(baseText.length, Math.floor(charBudget * 0.4)))
      );
      const noticeReserve = 95;
      const baseBudget = Math.max(0, charBudget - overlayBudget - noticeReserve);
      const keptBase = baseBudget > 0 ? baseText.slice(0, baseBudget).trimEnd() : "";
      const truncNotice = `... [Background page truncated to preserve active modal/overlay; ${fullText.length} total chars]`;
      const keptOverlay = activeOverlayText.slice(0, overlayBudget);
      finalMarkdown = [keptBase, truncNotice, keptOverlay].filter(Boolean).join("\n\n");
    } else {
      finalMarkdown = `${fullText.slice(0, charBudget)}\n\n... [Truncated at ${charBudget} chars; ${fullText.length} total chars]`;
    }
  }

  const visibleControls = document.body ? getVisibleFormControls(document.body) : [];
  const hasFormControls = visibleControls.length > 0;

  // Summarize filled vs. empty-required controls so re-reads immediately signal completed draft steps
  let filledControlsCount = 0;
  let emptyRequiredCount = 0;
  for (const ctrl of visibleControls) {
    const cTag = (ctrl.tagName || "").toUpperCase();
    const cType = ((ctrl.getAttribute && ctrl.getAttribute("type")) || ctrl.type || "").toLowerCase();
    const cRole = ((ctrl.getAttribute && ctrl.getAttribute("role")) || "").toLowerCase();
    const isReq = Boolean(
      ctrl.required ||
        (ctrl.hasAttribute && ctrl.hasAttribute("required")) ||
        (ctrl.getAttribute && ctrl.getAttribute("aria-required") === "true")
    );
    let hasValue = false;
    if (cType === "checkbox" || cType === "radio") {
      const ctrlChecked =
        typeof ctrl.checked === "boolean" ? ctrl.checked : Boolean(ctrl.hasAttribute && ctrl.hasAttribute("checked"));
      let hostChecked = false;
      let cHost = getShadowHost(ctrl);
      while (cHost && isSingleControlShadowHost(cHost)) {
        const hVal =
          typeof cHost.checked === "boolean"
            ? cHost.checked
            : Boolean(cHost.hasAttribute && cHost.hasAttribute("checked"));
        if (hVal) {
          hostChecked = true;
          break;
        }
        cHost = getShadowHost(cHost);
      }
      hasValue = Boolean(ctrlChecked || hostChecked);
    } else if (cRole === "checkbox" || cRole === "radio" || cRole === "switch") {
      hasValue = ctrl.getAttribute("aria-checked") === "true" || Boolean(ctrl.checked);
    } else if (ctrl.getAttribute && ctrl.getAttribute("contenteditable") === "true") {
      hasValue = Boolean((ctrl.textContent || "").trim());
    } else if (cTag === "SELECT") {
      hasValue = Boolean(typeof ctrl.value === "string" && ctrl.value.trim());
    } else {
      const rawVal = typeof ctrl.value === "string" ? ctrl.value : (ctrl.getAttribute && ctrl.getAttribute("value")) || "";
      hasValue = Boolean(rawVal.trim());
    }
    if (hasValue) filledControlsCount += 1;
    else if (isReq) emptyRequiredCount += 1;
  }

  // Detect obvious 404/error page shells from document title or top H1
  const h1El = document.querySelector("h1");
  const statusSample = `${document.title || ""} ${h1El ? h1El.textContent || "" : ""}`;
  const pageStatus = /\b(404|page not found|not found|502 bad gateway|503 service unavailable|site can.?t be reached)\b/i.test(
    statusSample
  )
    ? "404_or_error"
    : "ok";

  // Inspect active scroll container geometry (including `column-reverse` thread hosts) so agents
  // know their true visual position across virtualized scrolls.
  const computeViewportMetrics = () => {
    let targetEl = null;
    let containerLabel = "document";
    const findScrollableDescendant = (rootEl) => {
      if (!rootEl) return null;
      const candidates = [rootEl];
      if (typeof rootEl.querySelectorAll === "function") {
        for (const d of rootEl.querySelectorAll("div, ul, section, mws-messages-list")) candidates.push(d);
      }
      let best = null;
      let bestSpan = 0;
      for (const c of candidates) {
        if (typeof c.scrollHeight === "number" && typeof c.clientHeight === "number" && c.scrollHeight > c.clientHeight + 20) {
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
      const sidebarEl = document.querySelector("mws-conversations-list, nav");
      const inSidebar = (el) => Boolean(sidebarEl && el && (el === sidebarEl || isAncestorOf(sidebarEl, el)));

      let threadPaneRoot = null;
      let fallbackOverflowEl = null;
      let curr = firstMsg ? firstMsg.parentElement : null;
      while (curr && curr !== document.body && curr !== document.documentElement) {
        if (sidebarEl && (curr === sidebarEl || isAncestorOf(curr, sidebarEl))) break;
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

    if (messagingThread) {
      targetEl = findMessagingThreadScroller();
      if (targetEl) containerLabel = "messages-thread";
    } else if (sidebarMarkdown) {
      targetEl = findScrollableDescendant(document.querySelector("nav, mws-conversations-list"));
      if (targetEl) containerLabel = "conversations-list";
    }
    if (!targetEl) {
      targetEl = document.scrollingElement || document.documentElement || document.body;
    }

    const rawTop = targetEl && typeof targetEl.scrollTop === "number" ? targetEl.scrollTop : 0;
    const scrollHeight = targetEl && typeof targetEl.scrollHeight === "number" ? targetEl.scrollHeight : 0;
    const clientHeight = targetEl && typeof targetEl.clientHeight === "number" ? targetEl.clientHeight : 0;
    const maxScroll = Math.max(0, scrollHeight - clientHeight);
    let isColumnReverse = rawTop < 0;
    if (!isColumnReverse && rawTop === 0 && maxScroll > 0 && targetEl) {
      try {
        const st = window.getComputedStyle(targetEl);
        if (st && st.flexDirection === "column-reverse") {
          isColumnReverse = true;
        }
      } catch (_e) {}
    }
    const visualTop = isColumnReverse
      ? Math.max(0, Math.min(maxScroll, maxScroll + rawTop))
      : Math.max(0, Math.min(maxScroll, rawTop));
    const scrollPercent = maxScroll > 0 ? Math.min(100, Math.max(0, Math.round((visualTop / maxScroll) * 100))) : 100;
    return {
      container: containerLabel,
      scroll_top: Math.round(visualTop),
      scroll_height: Math.round(scrollHeight),
      client_height: Math.round(clientHeight),
      scroll_percent: scrollPercent,
      at_top: maxScroll === 0 || visualTop <= 2,
      at_bottom: maxScroll === 0 || visualTop >= maxScroll - 2,
    };
  };

  // Count visible collapsed disclosures (`aria-expanded="false"` and closed `<details>`) so agents
  // immediately spot expandable sections hiding additional fields or detail rows.
  let collapsedDisclosuresCount = 0;
  try {
    const collapsedNodes = querySelectorAllDeep('[aria-expanded="false"], details:not([open])', document);
    for (const cNode of collapsedNodes) {
      if (!isElementHidden(cNode, false)) {
        collapsedDisclosuresCount += 1;
      }
    }
  } catch (_e) {}

  return {
    title: document.title || "",
    url: currentUrl,
    markdown: finalMarkdown,
    char_count: fullText.length,
    unfiltered_char_count: unfilteredCharCount,
    selector_matched: cssSelector ? selectorMatchedCount : null,
    slice_filter:
      cssSelector || rawTextFilter
        ? { selector: cssSelector, text_filter: rawTextFilter }
        : null,
    truncated,
    is_subframe: isSubframe,
    has_form_controls: hasFormControls,
    include_refs: stampRefs,
    ref_epoch: stampRefs ? currentRefEpoch : null,
    viewport: computeViewportMetrics(),
    form_stats: {
      total: visibleControls.length,
      filled: filledControlsCount,
      empty_required: emptyRequiredCount,
      collapsed_disclosures: collapsedDisclosuresCount,
    },
    page_status: pageStatus,
    media_count: mediaCounter,
    embedded_documents: embeddedDocuments,
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { extractTabMarkdownReadOnly };
}
