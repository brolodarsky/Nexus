/**
 * tab_actions.js — Self-contained in-page action helpers for Nexus Browser Bridge.
 *
 * Loaded into the MV3 service worker via `importScripts("tab_actions.js")` in `background.js`
 * (and `require("./tab_actions.js")` in Node.js DOM tests). Every exported function is passed to
 * `chrome.scripting.executeScript({ func: ... })` and MUST stay 100% self-contained.
 */

/**
 * Probes whether a tab's DOM and client-side SPA views (Google Messages, HiringCafe,
 * Ashby `/application`, or generic loading shells / `[aria-busy="true"]`) have hydrated.
 *
 * Self-contained for MV3 `chrome.scripting.executeScript({ func })` serialization:
 * every helper and regex must stay inline inside this function body.
 *
 * @returns {{ ready: boolean, reason: string }} Readiness probe result consumed by `waitForTabAndSpaReady`.
 */
function checkSpaDomReadyInFrame() {
  const readyState = document.readyState || "";
  if (readyState !== "complete" && readyState !== "interactive") {
    return { ready: false, reason: "document_loading" };
  }
  const href = (window.location && window.location.href) || "";

  // Google Messages Web (Angular): require either rendered conversation/thread UI or QR pairing screen
  if (/messages\.google\.com\/web/i.test(href)) {
    const hasMessagesUi = Boolean(
      document.querySelector(
        "mws-conversation-list-item, mws-message-wrapper, [data-e2e-message-wrapper], qr-code, mws-pairing-page"
      )
    );
    return { ready: hasMessagesUi, reason: hasMessagesUi ? "messages_hydrated" : "messages_hydrating" };
  }

  // Prefer `innerText` (omits CSS-hidden nodes in Chrome) with `textContent` fallback for minimal mocks
  const bodyText = document.body
    ? (document.body.innerText || document.body.textContent || "").replace(/\s+/g, " ").trim()
    : "";
  const bodyLen = bodyText.length;

  // Linear-time loading-shell patterns (unanchored phrases cover both ASCII `...` and Unicode `…`)
  const SPA_LOADING_PLACEHOLDER_RE =
    /\b(?:loading\s+(?:your\s+|the\s+)?(?:saved\s+)?(?:feed|jobs?|application(?:\s+form)?|page|results?|content|data|dashboard|thread|messages?|form)|fetching\s+(?:your\s+|the\s+)?(?:application(?:\s+form)?|job(?:\s+details?)?|feed|jobs?|results?|data|form)|please\s+wait\s+while|initializing\s+(?:your\s+|the\s+)?(?:app|application|feed|page|dashboard))\b/i;
  const SHORT_SHELL_LOADING_RE = /\b(?:loading|fetching|initializing)\s*(?:\.\.\.|…)|\bplease\s+wait\b/i;
  const EXACT_SHORT_LOADING_RE = /^(?:loading|fetching|please\s+wait|just\s+a\s+moment|initializing)[.!…\s]*$/i;

  // Skip explicitly hidden or CSS-suppressed nodes (never treat HTML/BODY scroll-lock aria-hidden as hidden)
  const isNodeHidden = (el) => {
    if (!el) return true;
    const tag = (el.tagName || "").toUpperCase();
    if (tag === "HTML" || tag === "BODY") return false;
    if (el.hasAttribute && (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true")) {
      return true;
    }
    try {
      if (window && typeof window.getComputedStyle === "function") {
        const st = window.getComputedStyle(el);
        if (st && (st.display === "none" || st.visibility === "hidden")) return true;
      }
    } catch (_e) {}
    return false;
  };

  // Detect active `[aria-busy="true"]` containers without stalling on a tiny widget inside a long hydrated page
  let hasAriaBusy = false;
  const isBodyAttrBusy = Boolean(
    document.body && typeof document.body.getAttribute === "function" && document.body.getAttribute("aria-busy") === "true"
  );
  if (isBodyAttrBusy && !isNodeHidden(document.body)) {
    hasAriaBusy = true;
  } else if (typeof document.querySelectorAll === "function") {
    try {
      const busyNodes = document.querySelectorAll('[aria-busy="true"]');
      for (const busyEl of busyNodes) {
        if (isNodeHidden(busyEl)) continue;
        const bTag = (busyEl.tagName || "").toUpperCase();
        const bRole = (busyEl.getAttribute && (busyEl.getAttribute("role") || "").toLowerCase()) || "";
        const bId = busyEl.id || "";
        const isRootBusy =
          bTag === "BODY" || bTag === "MAIN" || bRole === "main" || bId === "__next" || bId === "root";
        if (isRootBusy || bodyLen < 1500) {
          hasAriaBusy = true;
          break;
        }
      }
    } catch (_e) {}
  } else if (typeof document.querySelector === "function") {
    const busyEl = document.querySelector('[aria-busy="true"]');
    if (busyEl && !isNodeHidden(busyEl) && bodyLen < 1500) {
      hasAriaBusy = true;
    }
  }

  // HiringCafe (`/saved?feed=...`, `/feed`, root): wait while loading shell, aria-busy, or sparse nav-only shell renders
  const isHiringCafe = /^https?:\/\/(?:[^/?#]+\.)?(?:hiringcafe\.com|hiring\.cafe)(?:[/?#]|$)/i.test(href);
  if (isHiringCafe) {
    if (hasAriaBusy) {
      return { ready: false, reason: "hiringcafe_aria_busy" };
    }
    if (bodyLen < 1500 && SPA_LOADING_PLACEHOLDER_RE.test(bodyText)) {
      return { ready: false, reason: "hiringcafe_hydrating" };
    }
    if (bodyLen < 160 && (SHORT_SHELL_LOADING_RE.test(bodyText) || EXACT_SHORT_LOADING_RE.test(bodyText))) {
      return { ready: false, reason: "hiringcafe_hydrating" };
    }
    const hasEmptyOrAuthState =
      /\b(?:no\s+(?:saved\s+)?jobs?|0\s+jobs?|nothing\s+saved|no\s+results?|sign\s+in|log\s+in)\b/i.test(bodyText);
    const hasFeedContent =
      typeof document.querySelector === "function" &&
      Boolean(
        document.querySelector(
          'a[href*="/viewjob/"], a[href*="/job/"], a[href*="ashbyhq"], a[href*="greenhouse"], a[href*="lever.co"], article'
        )
      );
    if (!hasEmptyOrAuthState && !hasFeedContent && bodyLen < 450) {
      return { ready: false, reason: "hiringcafe_hydrating" };
    }
    // Wait briefly when SSR search-bar placeholder text rendered before React mounted the combobox <input>
    const hasUnhydratedSearchShell =
      /\bjob\s+title\s+or\s+keyword\b/i.test(bodyText) &&
      typeof document.querySelector === "function" &&
      !document.querySelector('input[type="text"], input[type="search"], input:not([type]), [role="combobox"], [role="searchbox"]');
    if (hasUnhydratedSearchShell) {
      return { ready: false, reason: "hiringcafe_hydrating_controls" };
    }
    return { ready: true, reason: "hiringcafe_hydrated" };
  }

  // Ashby `/application` forms: wait until "Fetching application form" clears and form controls (or closed notice) mount
  const isAshbyApp = /^https?:\/\/jobs\.ashbyhq\.com\/[^?#]+\/application(?:[/?#]|$)/i.test(href);
  if (isAshbyApp) {
    if (hasAriaBusy) {
      return { ready: false, reason: "ashby_aria_busy" };
    }
    if (bodyLen < 1500 && SPA_LOADING_PLACEHOLDER_RE.test(bodyText)) {
      return { ready: false, reason: "ashby_hydrating" };
    }
    if (bodyLen < 160 && (SHORT_SHELL_LOADING_RE.test(bodyText) || EXACT_SHORT_LOADING_RE.test(bodyText))) {
      return { ready: false, reason: "ashby_hydrating" };
    }
    const hasAshbyForm =
      typeof document.querySelector === "function" &&
      Boolean(document.querySelector('form, input:not([type="hidden"]), textarea, select, [role="form"]'));
    const hasAshbyNotice =
      /\b(?:no\s+longer\s+accepting|job\s+(?:not\s+found|closed|expired)|already\s+applied|application\s+submitted)\b/i.test(
        bodyText
      );
    if (!hasAshbyForm && !hasAshbyNotice && bodyLen < 450) {
      return { ready: false, reason: "ashby_hydrating" };
    }
    return { ready: true, reason: "ashby_hydrated" };
  }

  // LinkedIn profile/details SDUI routes: wait briefly while skeleton/loader dominates sparse <main>
  const isLinkedInProfile = /^https?:\/\/(?:www\.)?linkedin\.com\/in\//i.test(href);
  if (isLinkedInProfile && typeof document.querySelector === "function") {
    const mainEl = document.querySelector("main") || document.body;
    const mainTextLen = mainEl
      ? (mainEl.innerText || mainEl.textContent || "").replace(/\s+/g, " ").trim().length
      : bodyLen;
    const loaderEl =
      mainEl && typeof mainEl.querySelector === "function"
        ? mainEl.querySelector('.artdeco-loader, [class*="skeleton"], .artdeco-spinner, [aria-label*="Loading" i]')
        : null;
    if (mainTextLen < 800 && loaderEl && !isNodeHidden(loaderEl)) {
      return { ready: false, reason: "linkedin_hydrating" };
    }
  }

  // Wait while an inline voice-note transcription or message translation is actively loading
  if (
    /\b(?:transcribing|generating\s+transcript(?:ion)?|loading\s+transcript(?:ion)?)(?:\s*(?:\.\.\.|…))?\b/i.test(
      bodyText
    )
  ) {
    return { ready: false, reason: "inline_transcription_loading" };
  }

  // Generic SPA loading-shell checks (length-bounded to avoid false stalls on long articles discussing loading UIs)
  if (hasAriaBusy) {
    return { ready: false, reason: "spa_aria_busy" };
  }
  if (bodyLen < 600 && SPA_LOADING_PLACEHOLDER_RE.test(bodyText)) {
    return { ready: false, reason: "spa_loading_placeholder" };
  }
  if (bodyLen < 160 && (SHORT_SHELL_LOADING_RE.test(bodyText) || EXACT_SHORT_LOADING_RE.test(bodyText))) {
    return { ready: false, reason: "spa_loading_placeholder" };
  }

  return { ready: bodyLen > 20 || readyState === "complete", reason: "dom_ready" };
}

/**
 * Executes a guarded non-submit (safe read-only `<form method="get">` filter submit, or opt-in
 * `allowSave` modal Save/Update/Done/Confirm) click on a transient `[data-nexus-ref]` element.
 * Always hard-blocks outbound sends (`Send`), applications (`Apply`), payments (`Pay`/`Checkout`),
 * deletions (`Delete`/`Remove`), logouts, and forms containing `password` or payment/SSN fields.
 *
 * @param {string} refId - Transient `data-nexus-ref` handle stamped by `extractTabMarkdownReadOnly`
 * @param {boolean} [allowSave=false] - Opt-in gate permitting local draft/profile Save/Update/Done/Confirm/Continue/Next clicks
 * @param {boolean} [allowRemoveItem=false] - Internal-only gate permitting scoped item Remove/Delete cleanup (never account/profile/inbox/all)
 */
function clickElementByRefInFrame(refId, allowSave = false, allowRemoveItem = false) {
  const permitSaveClick = Boolean(allowSave);
  const permitRemoveItemClick = Boolean(allowRemoveItem);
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
    const hostSr = getOpenOrClosedShadowRoot(host);
    if (!host || !hostSr) return false;
    return querySelectorAllDeep(CONTROL_SELECTOR, hostSr).length <= 1;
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
  // Inline epoch & stamped-URL CAS check prevents stale clicks after concurrent re-indexing or SPA route jumps.
  const liveUrl =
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
  const framePrefix = isSubframe ? `s${computeShortHash(liveUrl || "sub")}` : "f0";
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
      liveUrl ||
      ""
  );
  const activeDocPrefix = String(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-prefix")) ||
      (docState && docState.prefix) ||
      framePrefix
  );
  const epochMatch = String(refId || "").match(/^(f\d+|s[a-z0-9]+)_e(\d+)([a-z0-9]{2})_(\d+)$/i);
  const parsedEpochRef = epochMatch
    ? { prefix: epochMatch[1].toLowerCase(), epoch: Number(epochMatch[2]), urlTag: epochMatch[3].toLowerCase() }
    : null;
  const belongsToThisFrame = parsedEpochRef
    ? (!isSubframe && parsedEpochRef.prefix === "f0") ||
      (isSubframe &&
        (parsedEpochRef.prefix === framePrefix.toLowerCase() ||
          parsedEpochRef.prefix === activeDocPrefix.toLowerCase()))
    : false;
  if (!target) {
    if (
      parsedEpochRef &&
      belongsToThisFrame &&
      (activeDocEpoch === 0 ||
        parsedEpochRef.epoch !== activeDocEpoch ||
        (activeUrlTag && parsedEpochRef.urlTag !== activeUrlTag.toLowerCase()))
    ) {
      return {
        found: true,
        ref: refId,
        status: "stale_ref",
        reason: `Stale ref '${refId}' (tab was re-indexed or navigated; current epoch e${activeDocEpoch}${activeUrlTag || ""} on '${liveUrl || activeDocUrl}'). Re-run read_browser_tabs(include_refs=True) before clicking.`,
      };
    }
    return { found: false, ref: refId, status: "not_found" };
  }
  const stampedRefUrl = (target.getAttribute && target.getAttribute("data-nexus-ref-url")) || "";
  if (stampedRefUrl && liveUrl && stampedRefUrl !== liveUrl) {
    return {
      found: true,
      ref: refId,
      status: "stale_ref",
      tag: (target.tagName || "").toLowerCase(),
      reason: `Stale ref '${refId}': tab URL changed after ref was stamped (expected '${stampedRefUrl}', current '${liveUrl}'). Re-run read_browser_tabs(include_refs=True) before clicking.`,
    };
  }
  if (
    parsedEpochRef &&
    activeDocEpoch > 0 &&
    (parsedEpochRef.epoch !== activeDocEpoch ||
      (activeUrlTag && parsedEpochRef.urlTag !== activeUrlTag.toLowerCase()))
  ) {
    return {
      found: true,
      ref: refId,
      status: "stale_ref",
      tag: (target.tagName || "").toLowerCase(),
      reason: `Stale ref '${refId}' from epoch e${parsedEpochRef.epoch}${parsedEpochRef.urlTag} (current epoch e${activeDocEpoch}${activeUrlTag}). Re-run read_browser_tabs(include_refs=True) before clicking.`,
    };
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
  // Build full label bundle across text, value, aria-label, title, labelledby, and shadow host so
  // icon-only buttons like `<div aria-label="Delete listing">×</div>` never bypass `BLOCKED_CLICK_RE`.
  const labelledByText = resolveAriaLabelledBy(target);
  const shadowHostLabel = resolveShadowHostLabel(target);
  const valueText = typeof target.value === "string" ? target.value : (target.getAttribute && target.getAttribute("value")) || "";
  const ariaLabelText = (target.getAttribute && target.getAttribute("aria-label")) || "";
  const titleText = (target.getAttribute && target.getAttribute("title")) || "";
  const label = (
    target.textContent ||
    ariaLabelText ||
    titleText ||
    labelledByText ||
    shadowHostLabel ||
    valueText ||
    ""
  )
    .replace(/\s+/g, " ")
    .trim();
  // Collect icon hint tokens (matching `dom_extractor.js`'s `collectClickBundles`) so trash-icon Remove/Delete checks stay 1:1
  let iconHintParts = "";
  try {
    const elDataIcon = target.getAttribute ? target.getAttribute("data-icon") || "" : "";
    const elDataAction = target.getAttribute ? target.getAttribute("data-action") || "" : "";
    const childHints = [];
    if (typeof target.querySelector === "function") {
      const iconNode = target.querySelector("svg, i, [data-icon]");
      if (iconNode) {
        childHints.push(
          (iconNode.getAttribute && iconNode.getAttribute("data-icon")) || "",
          (iconNode.getAttribute && iconNode.getAttribute("aria-label")) || "",
          iconNode.className ? String(iconNode.className.baseVal || iconNode.className) : ""
        );
      }
      const useNode = target.querySelector("use");
      if (useNode && useNode.getAttribute) {
        childHints.push(useNode.getAttribute("href") || useNode.getAttribute("xlink:href") || "");
      }
    }
    iconHintParts = [elDataIcon, elDataAction, ...childHints].filter(Boolean).join(" ").toLowerCase();
  } catch (_e) {}

  const labelBundle = [target.textContent || "", valueText, ariaLabelText, titleText, labelledByText, shadowHostLabel, iconHintParts]
    .join(" ")
    .replace(/\s+/g, " ")
    .trim();

  const BLOCKED_CLICK_RE =
    /\b(send|submit|save|publish|unpublish|republish|relist|re-list|appeal|pay|payment|payout|withdraw|withdrawal|book appointment|apply now|complete application|place order|checkout|purchase|buy now|delete|remove|trash|unsubscribe|confirm|sign out|log out)\b/i;
  const BLOCKED_ATTR_RE =
    /(?:^|[-_\s])(?:send|submit|save|publish|relist|appeal|delete|payment|pay|checkout)[-_](?:btn|button)(?:$|[-_\s])/i;
  // Two-tier safety split: when `allowSave === true`, irreversible/outbound/financial/destructive/OAuth controls
  // stay PERMANENTLY blocked while non-sensitive local modal/profile Save/Update/Done/Confirm/Continue/Next unlock.
  const HARD_BLOCKED_CLICK_RE =
    /\b(send|publish|unpublish|republish|relist|re-list|appeal|pay|payment|payout|withdraw|withdrawal|book appointment|apply|apply now|complete application|submit application|place order|checkout|purchase|buy now|delete|remove|trash|unsubscribe|sign out|log out|sign in|log in)\b|continue\s+with\s+(?:google|apple|github|microsoft|linkedin|facebook|sso|email|passkey)/i;
  const HARD_BLOCKED_ATTR_RE =
    /(?:^|[-_\s])(?:send|publish|relist|appeal|delete|remove|payment|pay|checkout|apply|logout|signout)[-_](?:btn|button)(?:$|[-_\s])/i;
  const GATED_SAVE_CLICK_RE =
    /\b(save|update|done|confirm|continue|next|upload(?:\s+file)?|generate\s+report|request\s+report|export|download)\b/i;
  const GATED_SAVE_ATTR_RE =
    /(?:^|[-_\s])(?:save|continue|next|upload|export|download)[-_](?:btn|button)(?:$|[-_\s])/i;
  // Mirrors dom_extractor.js: read-only report/export submits stay clickable without `allowSave` when non-sensitive.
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
    iconHintParts,
  ]
    .join(" ")
    .toLowerCase();

  const isSubmitControl =
    explicitType === "submit" ||
    (tag === "INPUT" && propType === "submit") ||
    (tag === "BUTTON" && !explicitType && propType === "submit" && hasFormOwner);

  // Approves local draft/profile Save/Update/Done/Confirm buttons strictly when `allowSave === true`,
  // never hard-blocked, and owning `<form>` (if any) holds zero password/payment/SSN inputs (files ARE allowed).
  const isSafeGatedSaveControl = (el) => {
    if (!permitSaveClick || !el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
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
        if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) return false;
      }
    }
    return true;
  };

  // Approves read-only report/export submit controls without `allowSave`, mirroring `dom_extractor.js`.
  const isSafeReadOnlyReportSubmit = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return false;
    if (HARD_BLOCKED_ATTR_RE.test(attrBundle) || (labelBundle && HARD_BLOCKED_CLICK_RE.test(labelBundle))) {
      return false;
    }
    const matchesReport =
      Boolean(labelBundle && READ_ONLY_REPORT_SUBMIT_RE.test(labelBundle)) ||
      /^(?:download|export)$/i.test(label.trim());
    if (!matchesReport) return false;
    const formEl = resolveOwnerForm(el);
    if (formEl) {
      const formControls = querySelectorAllDeep("input, textarea, select", formEl);
      for (const ctrl of formControls) {
        const cTag = (ctrl.tagName || "").toUpperCase();
        const cType = ((ctrl.getAttribute && ctrl.getAttribute("type")) || ctrl.type || "").trim().toLowerCase();
        if (cTag === "INPUT" && cType === "password") return false;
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
        if (ctrlHaystack && SENSITIVE_FORM_FIELD_RE.test(ctrlHaystack)) return false;
      }
    }
    return true;
  };

  const isSafeGatedRemoveItemControl = (el) => {
    if (!permitRemoveItemClick || !el || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (el.hasAttribute && el.hasAttribute("data-e2e-send-text-button")) return false;
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return false;
    if (HARD_BLOCKED_NON_REMOVE_RE.test(labelBundle || "")) return false;
    if (HARD_BLOCKED_REMOVE_SCOPE_RE.test(`${labelBundle || ""} ${attrBundle}`)) return false;
    return GATED_REMOVE_ATTR_RE.test(attrBundle) || Boolean(labelBundle && GATED_REMOVE_ITEM_RE.test(labelBundle));
  };

  const readOnlyReportAllowed = isSafeReadOnlyReportSubmit(target);
  const gatedSaveAllowed = isSafeGatedSaveControl(target);
  const gatedRemoveAllowed = isSafeGatedRemoveItemControl(target);
  const isSubmitOrDestructive =
    !readOnlyReportAllowed &&
    !gatedSaveAllowed &&
    !gatedRemoveAllowed &&
    (explicitType === "reset" ||
      propType === "reset" ||
      (isSubmitControl && !isSafeReadOnlyGetSubmit(target)) ||
      (target.hasAttribute && target.hasAttribute("data-e2e-send-text-button")) ||
      attrBundle.includes("send-button") ||
      attrBundle.includes("send_button") ||
      BLOCKED_ATTR_RE.test(attrBundle) ||
      Boolean(labelBundle && HARD_BLOCKED_CLICK_RE.test(labelBundle) && !isSafeReadOnlyGetSubmit(target)) ||
      Boolean(labelBundle && BLOCKED_CLICK_RE.test(labelBundle)));

  if (isSubmitOrDestructive) {
    return {
      found: true,
      ref: refId,
      status: "blocked",
      tag: tag.toLowerCase(),
      label: label.slice(0, 80),
      reason: "Blocked save, submit, publish, delete, relist, appeal, payment, send, or checkout control (non-destructive safety invariant).",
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
  // Replicate real mouse `mousedown` focus transfer before SPA navigation clicks so frameworks (e.g. Angular/React)
  // flush unsent drafts from a focused editable field; skip option/menuitem clicks so autocomplete popovers stay open.
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  if (activeEl && activeEl !== target && roleAttr !== "option" && roleAttr !== "menuitem") {
    const activeTag = (activeEl.tagName || "").toUpperCase();
    const activeCe = activeEl.getAttribute ? activeEl.getAttribute("contenteditable") : null;
    const isActiveEditable =
      activeTag === "INPUT" ||
      activeTag === "TEXTAREA" ||
      activeCe === "true" ||
      activeCe === "" ||
      activeCe === "plaintext-only";
    const activeContainsTarget = typeof activeEl.contains === "function" && activeEl.contains(target);
    if (isActiveEditable && !activeContainsTarget && typeof activeEl.blur === "function") {
      try {
        activeEl.blur();
      } catch (_e) {}
    }
  }
  // Compute target center inside viewport so frameworks listening for real pointer press coordinates
  // (e.g. Meta Comet PressResponder / React Aria `usePress`) accept the interaction. Do NOT pass
  // `view: window` in event init objects to avoid MV3 isolated-world Window-proxy `TypeError`.
  let clientX = 0;
  let clientY = 0;
  let hasRect = false;
  if (typeof target.getBoundingClientRect === "function") {
    try {
      const r = target.getBoundingClientRect();
      if (r && Number(r.width) > 0 && Number(r.height) > 0) {
        clientX = Math.round(Number(r.left) + Number(r.width) / 2);
        clientY = Math.round(Number(r.top) + Number(r.height) / 2);
        hasRect = true;
      }
    } catch (_e) {}
  }
  let pressTarget = target;
  if (hasRect && typeof document !== "undefined" && typeof document.elementFromPoint === "function") {
    try {
      const hit = document.elementFromPoint(clientX, clientY);
      if (hit && (hit === target || (typeof target.contains === "function" && target.contains(hit)))) {
        pressTarget = hit;
      }
    } catch (_e) {}
  }

  const dispatchPointerOrMouse = (evtName, usePointer, extra = {}) => {
    if (!pressTarget || typeof pressTarget.dispatchEvent !== "function") return null;
    const baseInit = {
      bubbles: true,
      cancelable: true,
      composed: true,
      button: 0,
      clientX,
      clientY,
      ...extra,
    };
    try {
      let evt = null;
      if (usePointer && typeof PointerEvent === "function") {
        evt = new PointerEvent(evtName, {
          pointerId: 1,
          pointerType: "mouse",
          isPrimary: true,
          ...baseInit,
        });
      } else if (typeof MouseEvent === "function") {
        evt = new MouseEvent(evtName, baseInit);
      }
      if (!evt) return null;
      const notCanceled = pressTarget.dispatchEvent(evt);
      return { canceled: notCanceled === false || Boolean(evt.defaultPrevented) };
    } catch (_e) {
      return null;
    }
  };

  if (typeof PointerEvent === "function" || typeof MouseEvent === "function") {
    dispatchPointerOrMouse("pointerover", true, { buttons: 0 });
    dispatchPointerOrMouse("mouseover", false, { buttons: 0 });
    const pdRes = dispatchPointerOrMouse("pointerdown", true, { buttons: 1, pressure: 0.5 });
    const mdRes = dispatchPointerOrMouse("mousedown", false, { buttons: 1, detail: 1 });
    const pressPrevented = Boolean((pdRes && pdRes.canceled) || (mdRes && mdRes.canceled));
    const isFocusableEl =
      tag === "BUTTON" ||
      tag === "INPUT" ||
      tag === "SELECT" ||
      tag === "TEXTAREA" ||
      tag === "A" ||
      tag === "SUMMARY" ||
      Boolean(target.hasAttribute && target.hasAttribute("tabindex"));
    if (!pressPrevented && isFocusableEl && typeof target.focus === "function") {
      try {
        target.focus({ preventScroll: true });
      } catch (_e) {}
    }
    dispatchPointerOrMouse("pointerup", true, { buttons: 0, pressure: 0 });
    dispatchPointerOrMouse("mouseup", false, { buttons: 0, detail: 1 });
  }

  const isNativeClickEl =
    tag === "A" ||
    tag === "BUTTON" ||
    tag === "INPUT" ||
    tag === "SUMMARY" ||
    tag === "LABEL" ||
    tag === "SELECT" ||
    tag === "OPTION" ||
    Boolean(target.closest && target.closest("a[href], button, label, summary"));
  if (
    isNativeClickEl ||
    typeof MouseEvent !== "function" ||
    Object.prototype.hasOwnProperty.call(target, "click")
  ) {
    target.click();
  } else {
    // Dispatch `detail: 1` click on custom ARIA pressables (e.g. `<div role="button">`) so React Aria
    // / Meta Comet PressResponder pairs it with the preceding pointer press instead of double-firing.
    const clickEvtRes = dispatchPointerOrMouse("click", false, { buttons: 0, detail: 1 });
    if (!clickEvtRes) {
      target.click();
    }
  }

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
  let targetBlankHref = "";
  try {
    const linkEl = tag === "A" ? target : (target.closest && target.closest("a[href]")) || null;
    if (linkEl) {
      const linkTarget = ((linkEl.getAttribute && linkEl.getAttribute("target")) || "").trim().toLowerCase();
      const rawHref = (linkEl.href || (linkEl.getAttribute && linkEl.getAttribute("href")) || "").trim();
      if (linkTarget === "_blank" && /^https?:\/\//i.test(rawHref)) {
        targetBlankHref = rawHref;
      }
    } else if (target.getAttribute) {
      const dataHref = (target.getAttribute("data-href") || target.getAttribute("data-url") || "").trim();
      if (/^https?:\/\//i.test(dataHref)) {
        targetBlankHref = dataHref;
      }
    }
  } catch (_e) {}

  const clickResult = {
    found: true,
    ref: refId,
    status: "clicked",
    tag: tag.toLowerCase(),
    label: label.slice(0, 80),
  };
  if (gatedSaveAllowed) {
    clickResult.save_gated = true;
  }
  if (gatedRemoveAllowed) {
    clickResult.remove_gated = true;
  }
  if (targetBlankHref) {
    clickResult.target_blank_href = targetBlankHref;
  }
  return clickResult;
}

/**
 * Self-contained MAIN-world popup tracker installed immediately before a `click_ref` action.
 * Observes `window.open(url, ...)` calls (including those returning `null` due to Chrome's
 * popup blocker lacking transient user activation) without changing return semantics.
 * Includes a self-clearing 1800ms failsafe timer so `window.open` is always restored.
 */
function installClickPopupTrackerInMainWorld() {
  try {
    if (window.__nexusPopupTracker && window.__nexusPopupTracker.origOpen) {
      clearTimeout(window.__nexusPopupTracker.timerId);
    } else {
      const origOpen = typeof window.open === "function" ? window.open : null;
      if (!origOpen) return { installed: false };
      const state = {
        origOpen,
        popups: [],
        timerId: null,
      };
      window.__nexusPopupTracker = state;
      window.open = function nexusTrackedOpen(rawUrl, target, features) {
        let resolvedUrl = "";
        try {
          if (rawUrl !== undefined && rawUrl !== null && String(rawUrl).trim()) {
            const parsed = new URL(String(rawUrl).trim(), window.location && window.location.href ? window.location.href : undefined);
            if (parsed.protocol === "http:" || parsed.protocol === "https:") {
              resolvedUrl = parsed.toString();
            }
          }
        } catch (_e) {}
        let winRef = null;
        try {
          winRef = state.origOpen.apply(this, arguments);
        } finally {
          if (resolvedUrl && state.popups.length < 5) {
            state.popups.push({
              url: resolvedUrl,
              blocked_by_browser: !winRef,
            });
          }
        }
        return winRef;
      };
    }
    window.__nexusPopupTracker.popups = [];
    window.__nexusPopupTracker.timerId = setTimeout(() => {
      try {
        const t = window.__nexusPopupTracker;
        if (t && t.origOpen) {
          window.open = t.origOpen;
          delete window.__nexusPopupTracker;
        }
      } catch (_e) {}
    }, 1800);
    return { installed: true };
  } catch (_e) {
    return { installed: false };
  }
}

/**
 * Self-contained MAIN-world cleanup & drain helper for `installClickPopupTrackerInMainWorld`.
 * Restores the original `window.open`, cancels the failsafe timer, and returns captured popups.
 */
function drainClickPopupTrackerInMainWorld() {
  try {
    const tracker = window.__nexusPopupTracker;
    if (!tracker) return { popups: [] };
    if (tracker.timerId) clearTimeout(tracker.timerId);
    if (tracker.origOpen) window.open = tracker.origOpen;
    const popups = Array.isArray(tracker.popups) ? tracker.popups.slice(0, 5) : [];
    delete window.__nexusPopupTracker;
    return { popups };
  } catch (_e) {
    return { popups: [] };
  }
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

  // Only scan generic body divs when NOT inside a resolved messaging thread so sidebar scrollers are never touched.
  // Skip hidden chrome/sidebar/overlay containers and narrow side panels on wide viewports so LinkedIn SDUI selects `<main>` or the document.
  if (!hasThread && !container && document.body && typeof document.body.querySelectorAll === "function") {
    const winW = Number((typeof window !== "undefined" && window.innerWidth) || 0);
    const mainEl = typeof document.querySelector === "function" ? document.querySelector("main") : null;
    const isInsideChromeOrOverlay = (el) => {
      let c = el;
      for (let d = 0; c && d < 8; d += 1) {
        const cTag = (c.tagName || "").toUpperCase();
        if (cTag === "NAV" || cTag === "ASIDE" || cTag === "HEADER") return true;
        const cCls = (c.className || "").toString().toLowerCase();
        if (cCls.includes("msg-overlay") || cCls.includes("chat-overlay")) return true;
        c = c.parentElement;
      }
      return false;
    };
    const allDivs = document.body.querySelectorAll("div, section, main, ul");
    let best = null;
    let bestScore = 0;
    for (const el of allDivs) {
      if (isInsideChromeOrOverlay(el)) continue;
      if (
        typeof el.scrollHeight === "number" &&
        typeof el.clientHeight === "number" &&
        el.scrollHeight > el.clientHeight + 40
      ) {
        try {
          const st = window.getComputedStyle(el);
          if (st && (st.display === "none" || st.visibility === "hidden")) continue;
          if (winW > 700 && typeof el.clientWidth === "number" && el.clientWidth > 0 && el.clientWidth < 360) continue;
          if (st && /^(auto|scroll|overlay)$/i.test(st.overflowY || "")) {
            const span = el.scrollHeight - el.clientHeight;
            const prefersMain =
              mainEl && (el === mainEl || (typeof el.contains === "function" && el.contains(mainEl))) ? 1_000_000 : 0;
            const score = prefersMain + span;
            if (score > bestScore) {
              best = el;
              bestScore = score;
            }
          }
        } catch (_e) {}
      }
    }
    if (best) {
      container = best;
      containerLabel = mainEl && best === mainEl ? "main" : "container";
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

  let isDocScroller =
    container === document.scrollingElement || container === document.documentElement || container === document.body;

  for (let idx = 0; idx < stepCount; idx += 1) {
    const prevMsgCount = hasThread
      ? document.querySelectorAll("mws-message-wrapper, [data-e2e-message-wrapper]").length
      : 0;
    let { scrollHeight, clientHeight, maxScroll, isColumnReverse, visualTop } = readScrollState(container);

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
    // Pass-1 fallback: if a nested SPA wrapper refuses to move while the document itself scrolls, switch to `scrollingElement`
    if (idx === 0 && !hasThread && !isDocScroller && maxScroll > 0 && nextVisualTop !== visualTop) {
      const afterNested = readScrollState(container);
      const docEl = document.scrollingElement || document.documentElement || document.body;
      const docState = readScrollState(docEl);
      if (Math.abs(afterNested.visualTop - visualTop) < 1 && docEl && docState.maxScroll > 20) {
        container = docEl;
        containerLabel = "document-fallback";
        isDocScroller = true;
        ({ scrollHeight, clientHeight, maxScroll, isColumnReverse, visualTop } = docState);
        const fbStep = Math.max(120, Math.round((clientHeight || 600) * 0.8));
        nextVisualTop =
          dir === "top"
            ? 0
            : dir === "bottom"
            ? maxScroll
            : dir === "up"
            ? Math.max(0, visualTop - fbStep)
            : Math.min(maxScroll, visualTop + fbStep);
        container.scrollTop = isColumnReverse ? nextVisualTop - maxScroll : nextVisualTop;
        if (typeof container.scrollTo === "function") {
          try {
            container.scrollTo({ top: container.scrollTop, behavior: "instant" });
          } catch (_e) {}
        }
      }
    }
    if (isDocScroller && typeof window.scrollTo === "function") {
      try {
        window.scrollTo(0, container.scrollTop);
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
 * Fetches `blob:`, `data:` (`image/*` / `application/pdf`), or same-origin/CORS `http(s):` media
 * and embedded document elements stamped with `data-nexus-media-id` into base64 payloads.
 *
 * Signature & Parameters:
 * - `maxItems` (`number`, default `8`): Cap on captured items per frame (modal/document items sorted first).
 * - `maxBytes` (`number`, default `15728640`): Per-item byte ceiling (15 MiB) preventing service-worker OOM.
 * - `includeErrors` (`boolean`, default `false`): When true, returns `{ items, errors }` diagnostics;
 *   when false, returns `items` directly for backward compatibility with direct callers.
 */
async function extractStampedMediaBlobsInFrame(maxItems = 8, maxBytes = 15728640, includeErrors = false) {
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
        const nodeSr = getOpenOrClosedShadowRoot(node);
        if (nodeSr) visitScope(nodeSr);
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
  const rawNodes = querySelectorAllDeep("[data-nexus-media-id]", document);
  // Prioritize modal/lightbox images and embedded PDF documents ahead of background thumbnails
  const rankNode = (el) => {
    const kind = (el.getAttribute && el.getAttribute("data-nexus-media-kind")) || "";
    const prio = (el.getAttribute && el.getAttribute("data-nexus-media-priority")) || "";
    if (kind === "document") return 0;
    if (prio === "modal") return 1;
    return 2;
  };
  const nodes = rawNodes
    .map((el, idx) => ({ el, rank: rankNode(el), idx }))
    .sort((a, b) => a.rank - b.rank || a.idx - b.idx)
    .slice(0, maxItems)
    .map((entry) => entry.el);

  const items = [];
  const errors = [];
  const isSafeFetchSrc = (raw) =>
    /^blob:/i.test(raw) ||
    /^https?:\/\//i.test(raw) ||
    /^data:image\/[a-z0-9.+-]+[;,]/i.test(raw) ||
    /^data:application\/pdf[;,]/i.test(raw);
  const bytesToBase64 = (bytes) => {
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    return btoa(binary);
  };
  // Decodes `data:` URIs locally without issuing network requests (works in both Chrome and Node.js mocks)
  const decodeDataUri = (dataUri) => {
    const commaIdx = dataUri.indexOf(",");
    if (commaIdx === -1) return null;
    const header = dataUri.slice(5, commaIdx);
    const body = dataUri.slice(commaIdx + 1);
    const isBase64 = /;base64/i.test(header);
    const mime = (header.split(";")[0] || "application/octet-stream").trim().toLowerCase();
    const rawStr = isBase64 ? atob(body) : decodeURIComponent(body);
    const bytes = new Uint8Array(rawStr.length);
    for (let i = 0; i < rawStr.length; i += 1) {
      bytes[i] = rawStr.charCodeAt(i);
    }
    return { mime, bytes };
  };

  for (const el of nodes) {
    const mediaId = (el.getAttribute && el.getAttribute("data-nexus-media-id")) || "";
    const docUrlAttr = (el.getAttribute && el.getAttribute("data-nexus-doc-url")) || "";
    const tag = (el.tagName || "").toUpperCase();
    const srcChild =
      typeof el.querySelector === "function" ? el.querySelector("source[src]") : null;
    const src =
      docUrlAttr ||
      el.currentSrc ||
      el.src ||
      (el.getAttribute && (el.getAttribute("src") || el.getAttribute("data"))) ||
      (srcChild && (srcChild.src || (srcChild.getAttribute && srcChild.getAttribute("src")))) ||
      "";
    if (!mediaId || !src || !isSafeFetchSrc(src)) continue;

    const declaredKind = (el.getAttribute && el.getAttribute("data-nexus-media-kind")) || "";
    const isDocEl =
      declaredKind === "document" || tag === "EMBED" || tag === "OBJECT" || tag === "IFRAME";
    try {
      let mime = "";
      let bytes = null;
      if (/^data:/i.test(src)) {
        const decoded = decodeDataUri(src);
        if (!decoded) continue;
        mime = decoded.mime;
        bytes = decoded.bytes;
      } else {
        const resp = await fetch(src);
        if (!resp.ok) {
          errors.push({ media_id: mediaId, url: src, reason: `HTTP ${resp.status} while fetching media/document.` });
          continue;
        }
        const blob = await resp.blob();
        if (!blob) continue;
        mime = (blob.type || "").split(";")[0].trim().toLowerCase();
        bytes = new Uint8Array(await blob.arrayBuffer());
      }
      const isPdf = mime === "application/pdf" || isDocEl;
      const minBytes = isPdf ? 64 : tag === "AUDIO" ? 256 : 1024;
      if (!bytes || bytes.length < minBytes || bytes.length > maxBytes) {
        errors.push({
          media_id: mediaId,
          url: src,
          reason: `Media size (${bytes ? bytes.length : 0} bytes) outside allowed bounds [${minBytes}, ${maxBytes}].`,
        });
        continue;
      }
      const resolvedKind = isPdf
        ? "document"
        : tag === "VIDEO"
        ? "video"
        : tag === "AUDIO"
        ? "audio"
        : "image";
      items.push({
        media_id: mediaId,
        kind: resolvedKind,
        mime_type: mime || (isPdf ? "application/pdf" : "application/octet-stream"),
        byte_length: bytes.length,
        alt: ((el.getAttribute && (el.getAttribute("alt") || el.getAttribute("title"))) || "").trim(),
        base64_data: bytesToBase64(bytes),
      });
    } catch (err) {
      errors.push({
        media_id: mediaId,
        url: src,
        reason: (err && err.message) || "Fetch failed (likely cross-origin CORS restriction).",
      });
      continue;
    }
  }
  return includeErrors ? { items, errors } : items;
}

/**
 * Dispatches synthetic pointer/mouse hover events (`pointerenter`, `pointerover`, `mouseenter`,
 * `mouseover`, `mousemove`) onto a transient `[data-nexus-ref]` element so JS-driven flyout
 * submenus and collapsed-rail tooltips mount before DOM extraction.
 *
 * Self-contained for MV3 `chrome.scripting.executeScript({ func })` serialization.
 * Blocks disabled controls, password/file/hidden inputs, and sensitive payment/bank/SSN fields.
 *
 * @param {string} refId - Transient `data-nexus-ref` handle stamped by `extractTabMarkdownReadOnly`
 */
function hoverElementByRefInFrame(refId) {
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
        const nodeSr = getOpenOrClosedShadowRoot(node);
        if (nodeSr) visitScope(nodeSr);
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

  const safeRef =
    typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(String(refId || ""))
      : String(refId || "").replace(/["\\]/g, "");
  const target = querySelectorAllDeep(`[data-nexus-ref="${safeRef}"]`, document)[0] || null;
  // Inline epoch & stamped-URL CAS check prevents stale hovers after concurrent re-indexing or SPA route jumps.
  const liveUrl =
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
  const framePrefix = isSubframe ? `s${computeShortHash(liveUrl || "sub")}` : "f0";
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
      liveUrl ||
      ""
  );
  const activeDocPrefix = String(
    (docEl && docEl.getAttribute && docEl.getAttribute("data-nexus-ref-prefix")) ||
      (docState && docState.prefix) ||
      framePrefix
  );
  const epochMatch = String(refId || "").match(/^(f\d+|s[a-z0-9]+)_e(\d+)([a-z0-9]{2})_(\d+)$/i);
  const parsedEpochRef = epochMatch
    ? { prefix: epochMatch[1].toLowerCase(), epoch: Number(epochMatch[2]), urlTag: epochMatch[3].toLowerCase() }
    : null;
  const belongsToThisFrame = parsedEpochRef
    ? (!isSubframe && parsedEpochRef.prefix === "f0") ||
      (isSubframe &&
        (parsedEpochRef.prefix === framePrefix.toLowerCase() ||
          parsedEpochRef.prefix === activeDocPrefix.toLowerCase()))
    : false;
  if (!target) {
    if (
      parsedEpochRef &&
      belongsToThisFrame &&
      (activeDocEpoch === 0 ||
        parsedEpochRef.epoch !== activeDocEpoch ||
        (activeUrlTag && parsedEpochRef.urlTag !== activeUrlTag.toLowerCase()))
    ) {
      return {
        found: true,
        ref: refId,
        status: "stale_ref",
        reason: `Stale ref '${refId}' (tab was re-indexed or navigated; current epoch e${activeDocEpoch}${activeUrlTag || ""} on '${liveUrl || activeDocUrl}'). Re-run read_browser_tabs(include_refs=True) before hovering.`,
      };
    }
    return { found: false, ref: refId, status: "not_found" };
  }
  const stampedRefUrl = (target.getAttribute && target.getAttribute("data-nexus-ref-url")) || "";
  if (stampedRefUrl && liveUrl && stampedRefUrl !== liveUrl) {
    return {
      found: true,
      ref: refId,
      status: "stale_ref",
      tag: (target.tagName || "").toLowerCase(),
      reason: `Stale ref '${refId}': tab URL changed after ref was stamped (expected '${stampedRefUrl}', current '${liveUrl}'). Re-run read_browser_tabs(include_refs=True) before hovering.`,
    };
  }
  if (
    parsedEpochRef &&
    activeDocEpoch > 0 &&
    (parsedEpochRef.epoch !== activeDocEpoch ||
      (activeUrlTag && parsedEpochRef.urlTag !== activeUrlTag.toLowerCase()))
  ) {
    return {
      found: true,
      ref: refId,
      status: "stale_ref",
      tag: (target.tagName || "").toLowerCase(),
      reason: `Stale ref '${refId}' from epoch e${parsedEpochRef.epoch}${parsedEpochRef.urlTag} (current epoch e${activeDocEpoch}${activeUrlTag}). Re-run read_browser_tabs(include_refs=True) before hovering.`,
    };
  }

  const tag = (target.tagName || "").toUpperCase();
  const explicitType = ((target.getAttribute && target.getAttribute("type")) || "").trim().toLowerCase();
  const propType = (target.type || "").toLowerCase();
  const label = (
    target.textContent ||
    (target.getAttribute &&
      (target.getAttribute("aria-label") ||
        target.getAttribute("title") ||
        target.getAttribute("data-tooltip") ||
        target.getAttribute("data-title"))) ||
    ""
  )
    .replace(/\s+/g, " ")
    .trim();

  // Never hover password/file/hidden controls or sensitive banking/payment/tax inputs
  const SENSITIVE_FIELD_RE =
    /(?:\bcc[-_]|credit[-_ ]?card|card[-_ ]?number|\bcv[cv]\b|\bcsc\b|security[-_ ]?code|\bssn\b|social[-_ ]?security|password|routing[-_ ]?number|bank[-_ ]?account|iban)/i;
  const sensitivityHaystack = [
    target.getAttribute && target.getAttribute("autocomplete"),
    target.getAttribute && target.getAttribute("name"),
    target.id,
    target.getAttribute && target.getAttribute("aria-label"),
    target.getAttribute && target.getAttribute("placeholder"),
    label,
  ]
    .filter(Boolean)
    .join(" ");
  if (
    (tag === "INPUT" && (explicitType === "password" || explicitType === "file" || explicitType === "hidden" || propType === "password" || propType === "file" || propType === "hidden")) ||
    (sensitivityHaystack && SENSITIVE_FIELD_RE.test(sensitivityHaystack))
  ) {
    return {
      found: true,
      ref: refId,
      status: "blocked",
      tag: tag.toLowerCase(),
      label: label.slice(0, 80),
      reason: "Blocked hover on sensitive credential, file, or payment field.",
    };
  }

  let hostDisabled = false;
  let currHost = getShadowHost(target);
  while (currHost) {
    if (
      Boolean(currHost.disabled) ||
      (currHost.hasAttribute && currHost.hasAttribute("disabled")) ||
      (currHost.getAttribute && currHost.getAttribute("aria-disabled") === "true")
    ) {
      hostDisabled = true;
      break;
    }
    currHost = getShadowHost(currHost);
  }
  if (
    hostDisabled ||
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

  if (typeof target.scrollIntoView === "function") {
    try {
      target.scrollIntoView({ block: "center", behavior: "instant" });
    } catch (_e) {}
  }

  let clientX = 0;
  let clientY = 0;
  if (typeof target.getBoundingClientRect === "function") {
    try {
      const rect = target.getBoundingClientRect();
      if (rect && rect.width > 0 && rect.height > 0) {
        clientX = Math.round(rect.left + rect.width / 2);
        clientY = Math.round(rect.top + rect.height / 2);
      }
    } catch (_e) {}
  }

  // Dispatch pointer + mouse hover sequence (`enter` non-bubbling per DOM spec; `over`/`move` bubbling)
  // so React (`onMouseEnter`/`onPointerEnter`), AntD, Vue, and custom menu flyout listeners trigger reliably.
  const dispatchHoverEvent = (evtName, bubbles, usePointer) => {
    if (typeof target.dispatchEvent !== "function") return;
    const init = { bubbles, cancelable: true, composed: true, clientX, clientY };
    let evt = null;
    try {
      if (usePointer && typeof PointerEvent === "function") {
        evt = new PointerEvent(evtName, { ...init, pointerType: "mouse", isPrimary: true });
      } else if (typeof MouseEvent === "function") {
        evt = new MouseEvent(evtName, init);
      } else if (typeof Event === "function") {
        evt = new Event(evtName, { bubbles, composed: true });
      } else {
        evt = { type: evtName, ...init };
      }
      target.dispatchEvent(evt);
    } catch (_e) {}
  };

  dispatchHoverEvent("pointerenter", false, true);
  dispatchHoverEvent("pointerover", true, true);
  dispatchHoverEvent("mouseenter", false, false);
  dispatchHoverEvent("mouseover", true, false);
  dispatchHoverEvent("mousemove", true, false);

  return {
    found: true,
    ref: refId,
    status: "hovered",
    tag: tag.toLowerCase(),
    label: label.slice(0, 80),
  };
}

/**
 * Self-contained Set-of-Mark (SoM) visual badge overlay & 2D spatial layout analyzer (`v1.8.2`).
 *
 * Paints high-contrast `[ref]` pill badges directly over in-viewport `[data-nexus-ref]` controls
 * (including open Shadow DOM controls) so cheap vision models can map visual layout directly to
 * deterministic Nexus refs without guessing `(x, y)` coordinates or bypassing DOM safety guards.
 *
 * Signature & Parameters:
 * - `options.annotate` (`boolean`, default `true`): When true, injects `#__nexus_som_overlay__` badges.
 * - `options.maxBadges` (`number`, default `90`): Upper cap preventing badge clutter on massive feeds.
 * - Returns `Promise<object>`: Layout archetype, detected landmark regions, fold counts, and visible refs.
 */
async function renderSetOfMarkOverlayInFrame(options = {}) {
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
  const annotate = options.annotate !== false;
  const maxBadges = Math.min(150, Math.max(1, Number(options.maxBadges) || 90));

  // Self-contained composed-tree query helper (must remain inline for MV3 `.toString()` injection)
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
        const nodeSr = getOpenOrClosedShadowRoot(node);
        if (nodeSr) visitScope(nodeSr);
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

  const isNodeHidden = (el) => {
    if (!el) return true;
    const tag = (el.tagName || "").toUpperCase();
    if (tag === "HTML" || tag === "BODY") return false;
    if (el.hasAttribute && (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true")) {
      return true;
    }
    try {
      if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
        const st = window.getComputedStyle(el);
        if (st && (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0)) {
          return true;
        }
      }
    } catch (_e) {}
    return false;
  };

  const getSafeRect = (el) => {
    if (!el || typeof el.getBoundingClientRect !== "function") return null;
    try {
      const r = el.getBoundingClientRect();
      if (r && (Number(r.width) > 0 || Number(r.height) > 0)) {
        return {
          left: Number(r.left || 0),
          top: Number(r.top || 0),
          right: Number(r.right !== undefined ? r.right : Number(r.left || 0) + Number(r.width || 0)),
          bottom: Number(r.bottom !== undefined ? r.bottom : Number(r.top || 0) + Number(r.height || 0)),
          width: Number(r.width || 0),
          height: Number(r.height || 0),
        };
      }
    } catch (_e) {}
    return null;
  };

  const vw =
    (typeof window !== "undefined" && Number(window.innerWidth)) ||
    (document.documentElement && Number(document.documentElement.clientWidth)) ||
    1280;
  const vh =
    (typeof window !== "undefined" && Number(window.innerHeight)) ||
    (document.documentElement && Number(document.documentElement.clientHeight)) ||
    800;
  const scrollEl = document.scrollingElement || document.documentElement || document.body;
  const sh = Math.max(vh, Number((scrollEl && scrollEl.scrollHeight) || vh));
  const pagesTall = Math.max(1, Number((sh / Math.max(1, vh)).toFixed(1)));

  // 1. Detect 2D spatial layout regions (modals, header, sidebars, drawers, main content)
  const regions = [];
  let hasActiveModal = false;
  let hasLeftSidebar = false;
  let hasRightDrawer = false;
  let mainMultiColumn = false;

  const isInsideAncestorRect = (rect, regionList, kind) =>
    regionList.some(
      (reg) =>
        reg.kind === kind &&
        rect.left + rect.width / 2 >= reg.x &&
        rect.left + rect.width / 2 <= reg.x + reg.w &&
        rect.top + rect.height / 2 >= reg.y &&
        rect.top + rect.height / 2 <= reg.y + reg.h
    );

  try {
    const modals = querySelectorAllDeep('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]', document);
    for (const m of modals) {
      if (isNodeHidden(m)) continue;
      const r = getSafeRect(m);
      if (r && r.width >= 160 && r.height >= 100 && r.bottom > 0 && r.top < vh) {
        hasActiveModal = true;
        regions.push({ kind: "modal", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
        break;
      }
    }

    const headers = querySelectorAllDeep('header, [role="banner"]', document);
    for (const h of headers) {
      if (isNodeHidden(h)) continue;
      const r = getSafeRect(h);
      if (r && r.width >= 200 && r.height >= 24 && r.height <= vh * 0.25 && r.bottom > 0 && r.top < vh) {
        regions.push({ kind: "top-bar", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
        break;
      }
    }

    const sides = querySelectorAllDeep('nav, aside, [role="navigation"], [role="complementary"]', document);
    for (const s of sides) {
      if (isNodeHidden(s)) continue;
      const r = getSafeRect(s);
      if (!r || r.width < 60 || r.height < 24 || r.bottom <= 0 || r.top >= vh) continue;
      const centerX = r.left + r.width / 2;
      if (centerX < vw * 0.35 && r.height > vh * 0.3) {
        if (!hasLeftSidebar) {
          hasLeftSidebar = true;
          regions.push({ kind: "left-sidebar", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
        }
      } else if (centerX > vw * 0.65 && r.height > vh * 0.3) {
        if (!hasRightDrawer) {
          hasRightDrawer = true;
          regions.push({ kind: "right-drawer", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
        }
      } else if (r.height <= vh * 0.25 && !regions.some((reg) => reg.kind === "top-nav")) {
        regions.push({ kind: "top-nav", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
      }
    }

    const mains = querySelectorAllDeep('main, [role="main"]', document);
    for (const mn of mains) {
      if (isNodeHidden(mn)) continue;
      const r = getSafeRect(mn);
      if (r && r.width >= 200 && r.height >= 80) {
        regions.push({ kind: "main", x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
        // Detect side-by-side multi-column layouts inside `<main>` (2+ wide horizontally non-overlapping children)
        const wideChildren = [];
        const mKids = mn.children || [];
        for (const kid of mKids) {
          if (isNodeHidden(kid)) continue;
          const kr = getSafeRect(kid);
          if (kr && kr.width >= 180 && kr.height >= 120) wideChildren.push(kr);
        }
        if (wideChildren.length >= 2) {
          for (let i = 0; i < wideChildren.length && !mainMultiColumn; i += 1) {
            for (let j = i + 1; j < wideChildren.length; j += 1) {
              const a = wideChildren[i];
              const b = wideChildren[j];
              const horizGap = Math.max(b.left - a.right, a.left - b.right);
              const vertOverlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
              if (horizGap >= -20 && vertOverlap > 80) {
                mainMultiColumn = true;
                break;
              }
            }
          }
        }
        break;
      }
    }
  } catch (_e) {}

  let layoutArchetype = "single-column";
  if (hasActiveModal) {
    layoutArchetype = "modal-over-page";
  } else if (hasLeftSidebar && hasRightDrawer) {
    layoutArchetype = "three-pane (left-sidebar + main + right-drawer)";
  } else if (hasLeftSidebar) {
    layoutArchetype = "split-pane (left-sidebar + main)";
  } else if (hasRightDrawer) {
    layoutArchetype = "split-pane (main + right-drawer)";
  } else if (mainMultiColumn) {
    layoutArchetype = "multi-column";
  }

  // Remove any stale overlay BEFORE hit-testing `elementFromPoint` so prior badges never self-occlude
  try {
    const stalePre = typeof document.getElementById === "function" ? document.getElementById("__nexus_som_overlay__") : null;
    if (stalePre && typeof stalePre.remove === "function") stalePre.remove();
    if (typeof document.querySelectorAll === "function") {
      for (const oldEl of document.querySelectorAll('[data-nexus-som="true"]')) {
        if (oldEl && typeof oldEl.remove === "function") oldEl.remove();
      }
    }
  } catch (_e) {}

  // Probes up to 3 viewport-clamped points to skip controls covered by higher-z-index popovers/modals
  const isRectOccluded = (el, rect) => {
    if (typeof document.elementFromPoint !== "function") return false;
    const cx = Math.min(vw - 2, Math.max(1, rect.left + rect.width / 2));
    const cy = Math.min(vh - 2, Math.max(1, rect.top + rect.height / 2));
    const inset = Math.min(10, Math.max(2, rect.width * 0.25));
    const lx = Math.min(vw - 2, Math.max(1, rect.left + inset));
    const rx = Math.min(vw - 2, Math.max(1, rect.right - inset));
    const samples = [[cx, cy]];
    if (Math.abs(lx - cx) >= 4) samples.push([lx, cy]);
    if (Math.abs(rx - cx) >= 4) samples.push([rx, cy]);
    const elHost = getShadowHost(el);
    const maxWrapperArea = Math.max(rect.width * rect.height * 4, 24000);

    for (const [px, py] of samples) {
      let hit = null;
      try {
        hit = document.elementFromPoint(px, py);
      } catch (_e) {
        return false;
      }
      if (!hit) return false;
      // Pierce open or closed shadow roots to test actual topmost inner target
      let pierceGuard = 0;
      let hitSr = getOpenOrClosedShadowRoot(hit);
      while (hit && hitSr && typeof hitSr.elementFromPoint === "function" && pierceGuard < 8) {
        pierceGuard += 1;
        let inner = null;
        try {
          inner = hitSr.elementFromPoint(px, py);
        } catch (_e) {
          break;
        }
        if (!inner || inner === hit) break;
        hit = inner;
        hitSr = getOpenOrClosedShadowRoot(hit);
      }
      if (hit === el) return false;
      if (typeof el.contains === "function" && el.contains(hit)) return false;
      if (elHost && (hit === elHost || getShadowHost(hit) === elHost)) return false;
      if (typeof hit.contains === "function" && hit.contains(el)) {
        const hTag = (hit.tagName || "").toUpperCase();
        if (hTag === "LABEL" || hTag === "BUTTON" || hTag === "A" || hTag === "SUMMARY") return false;
        const hRect = getSafeRect(hit);
        if (hRect && hRect.width * hRect.height <= maxWrapperArea) return false;
      }
    }
    return true;
  };

  // 2. Collect `[data-nexus-ref]` controls and partition above/in/below viewport fold
  const refNodes = querySelectorAllDeep("[data-nexus-ref]", document);
  let aboveFoldCount = 0;
  let belowFoldCount = 0;
  let occludedCount = 0;
  const inViewportItems = [];

  for (const el of refNodes) {
    const refId = el.getAttribute ? el.getAttribute("data-nexus-ref") || "" : "";
    if (!refId || isNodeHidden(el)) continue;

    let rect = getSafeRect(el);
    if (!rect || rect.width < 4 || rect.height < 4) {
      // Hidden `<input type="file|checkbox|radio">` anchor fallback: badge its associated `<label for>` or nearest visible wrapper
      const elTag = (el.tagName || "").toUpperCase();
      const elType = elTag === "INPUT" ? ((el.getAttribute && el.getAttribute("type")) || el.type || "").toLowerCase() : "";
      if (elTag === "INPUT" && (elType === "file" || elType === "checkbox" || elType === "radio")) {
        const elId = el.id || "";
        if (elId && typeof document.querySelector === "function") {
          try {
            const safeId =
              typeof CSS !== "undefined" && typeof CSS.escape === "function"
                ? CSS.escape(elId)
                : elId.replace(/["\\]/g, "");
            const lblEl = document.querySelector(`label[for="${safeId}"]`);
            const lr = lblEl ? getSafeRect(lblEl) : null;
            if (lr && lr.width >= 4 && lr.height >= 4) rect = lr;
          } catch (_e) {}
        }
        if (!rect || rect.width < 4 || rect.height < 4) {
          let p = el.parentElement;
          for (let d = 0; p && d < 3; d += 1) {
            const pr = getSafeRect(p);
            if (pr && pr.width >= 4 && pr.height >= 4) {
              rect = pr;
              break;
            }
            p = p.parentElement;
          }
        }
      }
    }
    if (!rect || rect.width < 4 || rect.height < 4) {
      // Shadow-host fallback for custom elements whose inner `<input>` reports a collapsed rect
      let host = getShadowHost(el);
      while (host) {
        const hr = getSafeRect(host);
        if (hr && hr.width >= 4 && hr.height >= 4) {
          rect = hr;
          break;
        }
        host = getShadowHost(host);
      }
    }
    if (!rect || rect.width < 4 || rect.height < 4) continue;

    if (rect.bottom <= 0) {
      aboveFoldCount += 1;
      continue;
    }
    if (rect.top >= vh) {
      belowFoldCount += 1;
      continue;
    }
    if (rect.right <= 0 || rect.left >= vw) continue;

    if (isRectOccluded(el, rect)) {
      occludedCount += 1;
      continue;
    }

    const tag = (el.tagName || "").toUpperCase();
    const role = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
    const ceAttr = el.getAttribute ? el.getAttribute("contenteditable") : null;
    const isInput =
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      role === "combobox" ||
      role === "listbox" ||
      role === "searchbox" ||
      ceAttr === "true" ||
      ceAttr === "plaintext-only";

    let zone = "main";
    if (hasActiveModal && isInsideAncestorRect(rect, regions, "modal")) zone = "modal";
    else if (isInsideAncestorRect(rect, regions, "left-sidebar")) zone = "left-sidebar";
    else if (isInsideAncestorRect(rect, regions, "right-drawer")) zone = "right-drawer";
    else if (isInsideAncestorRect(rect, regions, "top-bar") || isInsideAncestorRect(rect, regions, "top-nav")) zone = "top-bar";

    const isOverlay = zone === "modal" || role === "menuitem" || role === "option";
    const category = isInput ? "input" : isOverlay ? "overlay" : "action";
    inViewportItems.push({ ref: refId, rect, zone, category });
  }

  // 3. Inject non-interactive fixed `#__nexus_som_overlay__` badge layer (capped to `maxBadges`)
  let annotatedCount = 0;
  if (annotate && document.body && typeof document.createElement === "function") {
    const stale = typeof document.getElementById === "function" ? document.getElementById("__nexus_som_overlay__") : null;
    if (stale && typeof stale.remove === "function") stale.remove();

    const overlay = document.createElement("div");
    overlay.id = "__nexus_som_overlay__";
    if (typeof overlay.setAttribute === "function") overlay.setAttribute("data-nexus-som", "true");
    if (overlay.style) {
      overlay.style.cssText =
        "position:fixed;left:0;top:0;width:100vw;height:100vh;pointer-events:none;z-index:2147483647;overflow:hidden;margin:0;padding:0;";
    }

    const COLOR_MAP = {
      input: { border: "#2563eb", tint: "rgba(37,99,235,0.10)" },
      overlay: { border: "#d97706", tint: "rgba(217,119,6,0.10)" },
      action: { border: "#059669", tint: "rgba(5,150,105,0.10)" },
    };
    // Track placed badge rectangles so nearby buttons don't stack identical pill coordinates directly over each other
    const placedPills = [];
    const badgesToRender = inViewportItems.slice(0, maxBadges);

    for (const item of badgesToRender) {
      const palette = COLOR_MAP[item.category] || COLOR_MAP.action;
      const bx = Math.max(0, Math.round(item.rect.left));
      const by = Math.max(0, Math.round(item.rect.top));
      const bw = Math.max(8, Math.min(vw - bx, Math.round(item.rect.width)));
      const bh = Math.max(8, Math.min(vh - by, Math.round(item.rect.height)));

      const outline = document.createElement("div");
      if (outline.style) {
        outline.style.cssText = `position:fixed;left:${bx}px;top:${by}px;width:${bw}px;height:${bh}px;border:2px solid ${palette.border};background:${palette.tint};border-radius:3px;box-sizing:border-box;pointer-events:none;`;
      }
      overlay.appendChild(outline);

      const pillW = Math.max(32, item.ref.length * 7 + 8);
      const pillH = 16;
      let px = bx;
      let py = Math.max(0, by - pillH + 2);
      for (const prev of placedPills) {
        const overlapX = px < prev.x + prev.w && px + pillW > prev.x;
        const overlapY = py < prev.y + prev.h && py + pillH > prev.y;
        if (overlapX && overlapY) {
          py = Math.min(vh - pillH, py + pillH + 1);
        }
      }
      placedPills.push({ x: px, y: py, w: pillW, h: pillH });

      const pill = document.createElement("span");
      pill.textContent = item.ref;
      if (pill.style) {
        pill.style.cssText = `position:fixed;left:${px}px;top:${py}px;background:${palette.border};color:#ffffff;font:bold 11px/1.2 monospace;padding:1px 4px;border-radius:3px;white-space:nowrap;pointer-events:none;box-shadow:0 1px 2px rgba(0,0,0,0.35);`;
      }
      overlay.appendChild(pill);
      annotatedCount += 1;
    }

    if (typeof document.body.appendChild === "function") {
      document.body.appendChild(overlay);
    }

    // Flush synchronous layout on the newly injected overlay and yield with a pure timer.
    // Avoid `requestAnimationFrame`: Chromium suspends rAF callbacks indefinitely when a window
    // is occluded behind another app (e.g. an IDE) or minimized, hanging `executeScript`.
    if (overlay && typeof overlay.getBoundingClientRect === "function") {
      try {
        overlay.getBoundingClientRect();
      } catch (_layoutErr) {}
    }
    await new Promise((resolve) => setTimeout(resolve, 45));
  }

  return {
    annotated_count: annotatedCount,
    total_refs: refNodes.length,
    in_viewport_refs: inViewportItems.length,
    above_fold_refs: aboveFoldCount,
    below_fold_refs: belowFoldCount,
    occluded_refs: occludedCount,
    viewport_width: Math.round(vw),
    viewport_height: Math.round(vh),
    scroll_height: Math.round(sh),
    pages_tall: pagesTall,
    layout_archetype: layoutArchetype,
    regions: regions.slice(0, 8),
    visible_refs: inViewportItems.slice(0, maxBadges).map((item) => ({
      ref: item.ref,
      zone: item.zone,
      category: item.category,
    })),
  };
}

/**
 * Self-contained cleanup function removing any injected `#__nexus_som_overlay__` Set-of-Mark badges.
 */
function removeSetOfMarkOverlayInFrame() {
  let removed = 0;
  try {
    const byId = typeof document.getElementById === "function" ? document.getElementById("__nexus_som_overlay__") : null;
    if (byId && typeof byId.remove === "function") {
      byId.remove();
      removed += 1;
    }
    if (typeof document.querySelectorAll === "function") {
      for (const el of document.querySelectorAll('[data-nexus-som="true"]')) {
        if (el && typeof el.remove === "function") {
          el.remove();
          removed += 1;
        }
      }
    }
  } catch (_e) {}
  return { removed };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    checkSpaDomReadyInFrame,
    clickElementByRefInFrame,
    installClickPopupTrackerInMainWorld,
    drainClickPopupTrackerInMainWorld,
    hoverElementByRefInFrame,
    scrollTabViewportInFrame,
    extractStampedMediaBlobsInFrame,
    renderSetOfMarkOverlayInFrame,
    removeSetOfMarkOverlayInFrame,
  };
}
