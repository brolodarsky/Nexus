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
function extractTabMarkdownReadOnly(maxChars, includeRefs = false, selector = null, textFilter = null) {
  const charBudget = typeof maxChars === "number" && maxChars > 0 ? maxChars : 20000;
  const stampRefs = Boolean(includeRefs);
  const cssSelector = typeof selector === "string" && selector.trim() ? selector.trim() : null;
  const rawTextFilter = typeof textFilter === "string" && textFilter.trim() ? textFilter.trim() : null;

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
  let refCounter = 0;
  let mediaCounter = 0;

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
        if (node.shadowRoot) {
          visitScope(node.shadowRoot);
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

  // Clear stale `data-nexus-ref` and `data-nexus-media-id` stamps across light DOM and open Shadow DOM
  try {
    if (stampRefs) {
      const priorStamped = querySelectorAllDeep("[data-nexus-ref]", document);
      for (const node of priorStamped) {
        if (node && typeof node.removeAttribute === "function") {
          node.removeAttribute("data-nexus-ref");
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

  // Hard blocklist ensuring non-submit button ref stamping and click_ref never trigger sends, checkouts, or deletions
  const BLOCKED_CLICK_RE =
    /\b(send|submit|book appointment|apply now|complete application|place order|checkout|pay|purchase|buy now|delete|remove|trash|unsubscribe|confirm|sign out|log out)\b/i;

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

  const isBlockedClickElement = (el) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return true;
    const tag = (el.tagName || "").toUpperCase();
    // Distinguish explicit `<button type="submit">` from HTML5's implicit `el.type === "submit"`
    // on un-typed `<button>` elements, which only submit when owned by a `<form>`
    const explicitType = ((el.getAttribute && el.getAttribute("type")) || "").trim().toLowerCase();
    const propType = (el.type || "").toLowerCase();
    if (explicitType === "reset" || propType === "reset") return true;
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

    const attrBundle = [
      el.className ? el.className.toString() : "",
      el.id || "",
      el.getAttribute ? el.getAttribute("name") || "" : "",
      el.getAttribute ? el.getAttribute("data-testid") || "" : "",
      el.getAttribute ? el.getAttribute("data-e2e") || "" : "",
    ]
      .join(" ")
      .toLowerCase();
    if (attrBundle.includes("send-button") || attrBundle.includes("send_button")) return true;

    const shadowHostLabel = resolveShadowHostLabel(el);
    const labelBundle = [
      el.textContent || "",
      typeof el.value === "string" ? el.value : (el.getAttribute && el.getAttribute("value")) || "",
      (el.getAttribute && el.getAttribute("aria-label")) || "",
      (el.getAttribute && el.getAttribute("title")) || "",
      shadowHostLabel,
    ]
      .join(" ")
      .replace(/\s+/g, " ")
      .trim();
    return Boolean(labelBundle && BLOCKED_CLICK_RE.test(labelBundle));
  };

  // Assigns (or reuses if visited in both main and modal walks) a transient `data-nexus-ref` handle
  const assignFormRef = (el) => {
    if (!stampRefs || !el) return "";
    const existingRef = typeof el.getAttribute === "function" ? el.getAttribute("data-nexus-ref") : null;
    if (existingRef) return existingRef;
    refCounter += 1;
    const refId = `${framePrefix}_${refCounter}`;
    if (typeof el.setAttribute === "function") {
      el.setAttribute("data-nexus-ref", refId);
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

  // Checks if an element is visually hidden via inline attributes, computed CSS, or native `checkVisibility()`
  const isElementHidden = (el, skipBoilerplate) => {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    const tag = el.tagName.toUpperCase();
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
    if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") return true;
    const hoverLink = isHoverHiddenLink(el);
    try {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return true;
      // Catch CSS fade-out / closed transition modals while preserving hover-only external links & MockNode
      if (!hoverLink && style.opacity !== undefined && style.opacity !== "" && parseFloat(style.opacity) === 0) {
        return true;
      }
    } catch (_e) {}
    if (!hoverLink && typeof el.checkVisibility === "function") {
      try {
        if (el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) === false) {
          return true;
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
    if (!host || !host.shadowRoot) return false;
    const innerControls = querySelectorAllDeep(CONTROL_SELECTOR, host.shadowRoot);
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
    if (isElementHidden(el, skipBoilerplate)) {
      return "";
    }

    const tag = el.tagName.toUpperCase();

    // Collect children (including open shadowRoot children if web components are used)
    const hasShadowChildren = Boolean(el.shadowRoot && el.shadowRoot.childNodes);
    const shadowNodes = hasShadowChildren ? Array.from(el.shadowRoot.childNodes) : [];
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

    // Links: preserve href if it resolves to http/https (including root-relative SPA routes)
    if (tag === "A") {
      const rawText = renderChildren().replace(/\s+/g, " ").trim();
      const text =
        rawText ||
        ((el.getAttribute("aria-label") || el.getAttribute("title") || "").replace(/\s+/g, " ").trim());
      if (!text) return "";
      const rawHref = el.href || el.getAttribute("href") || "";
      const resolvedHref = resolveAbsoluteHttpUrl(rawHref);
      if (resolvedHref) {
        return `[${text}](${resolvedHref})`;
      }
      return text;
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
      return renderChildren(listDepth).trim();
    }

    // Tables -> Markdown table rows
    if (tag === "TABLE") {
      const rows = el.querySelectorAll("tr");
      const mdRows = [];
      for (const tr of rows) {
        const cells = Array.from(tr.querySelectorAll("th, td")).map((cell) =>
          (cell.textContent || "").replace(/\s+/g, " ").replace(/\|/g, "\\|").trim()
        );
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
        // Stamp ref on non-blocked action buttons and safe read-only `<form method="get">` filter submits
        if (stampRefs && btnVal.length <= 80 && !isBlockedClickElement(el)) {
          const refId = assignFormRef(el);
          if (refId) {
            return `\n\`[Button: ${btnVal}, ref=${refId}]\`\n`;
          }
        }
        return `\n[Button: ${btnVal}]\n`;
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
        const resolvedLbl = directAria || resolveShadowHostLabel(el);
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
      const fieldKind = roleAttr === "combobox" || hasPopup === "listbox" ? "combobox" : inputType;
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

    if (elRole === "checkbox" || elRole === "radio" || elRole === "switch") {
      // Avoid double-stamping when a custom host with `role="checkbox"` wraps a visible inner native input
      if (el.shadowRoot) {
        const innerNativeToggles = querySelectorAllDeep('input[type="checkbox"], input[type="radio"]', el.shadowRoot);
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

    // Stamp non-submit action/pagination buttons (or safe read-only GET filter submits) when include_refs=True
    if (stampRefs && tag === "BUTTON" && !isBlockedClickElement(el)) {
      const btnLabel = (
        renderChildren() ||
        el.getAttribute("aria-label") ||
        el.getAttribute("title") ||
        resolveAriaLabelledBy(el) ||
        resolveShadowHostLabel(el) ||
        ""
      )
        .replace(/\s+/g, " ")
        .trim();
      if (btnLabel && btnLabel.length <= 80) {
        const refId = assignFormRef(el);
        return `\n\`[Button: ${btnLabel}, ref=${refId}]\`\n`;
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

      const lines = [];
      for (const item of rawItems) {
        if (lines.length >= 50) break;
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
      return `## Inbox Conversations (${lines.length} visible)\n\n${lines.join("\n")}${paginationLine}`;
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

        // Extract media attachments & stamp `data-nexus-media-id` for optional local disk capture
        const mediaMarkers = [];
        const seenMediaEls = new Set();
        const imgNodes = node.querySelectorAll ? node.querySelectorAll("img") : [];
        for (const img of imgNodes) {
          if (seenMediaEls.has(img) || isElementHidden(img, false)) continue;
          if (typeof img.closest === "function" && img.closest('mws-link-preview, [class*="link-preview"]')) continue;
          const iCls = (img.className || "").toString().toLowerCase();
          if (iCls.includes("avatar")) continue;
          const wAttr = Number(img.getAttribute("width") || 0);
          if (wAttr > 0 && wAttr <= 40) continue;
          seenMediaEls.add(img);
          mediaCounter += 1;
          const mediaId = `media_${mediaCounter}`;
          if (typeof img.setAttribute === "function") img.setAttribute("data-nexus-media-id", mediaId);
          const altRaw = (img.getAttribute("alt") || "").replace(/\s+/g, " ").trim();
          const altSuffix = altRaw && !/^image$/i.test(altRaw) ? `: ${altRaw}` : "";
          mediaMarkers.push(`📷 [Image Attachment #${mediaCounter}${altSuffix}]`);
        }

        const vidNodes = node.querySelectorAll ? node.querySelectorAll("video, mws-video-attachment, [data-e2e-video-attachment]") : [];
        for (const vid of vidNodes) {
          if (isElementHidden(vid, false)) continue;
          const targetVid = vid.tagName && vid.tagName.toUpperCase() === "VIDEO" ? vid : (vid.querySelector && vid.querySelector("video")) || vid;
          if (seenMediaEls.has(targetVid)) continue;
          seenMediaEls.add(targetVid);
          mediaCounter += 1;
          const mediaId = `media_${mediaCounter}`;
          if (typeof targetVid.setAttribute === "function") targetVid.setAttribute("data-nexus-media-id", mediaId);
          mediaMarkers.push(`🎬 [Video Attachment #${mediaCounter}]`);
        }

        const audNodes = node.querySelectorAll ? node.querySelectorAll("audio, mws-audio-attachment") : [];
        for (const aud of audNodes) {
          if (isElementHidden(aud, false)) continue;
          const targetAud = aud.tagName && aud.tagName.toUpperCase() === "AUDIO" ? aud : (aud.querySelector && aud.querySelector("audio")) || aud;
          if (seenMediaEls.has(targetAud)) continue;
          seenMediaEls.add(targetAud);
          mediaCounter += 1;
          const mediaId = `media_${mediaCounter}`;
          if (typeof targetAud.setAttribute === "function") targetAud.setAttribute("data-nexus-media-id", mediaId);
          mediaMarkers.push(`🎙️ [Audio Attachment #${mediaCounter}]`);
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
      if (bodyMarkdown.length < 200 && document.body) {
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

  // 5. Active Overlay / Chat / Portal Modal Extraction Pass
  // Captures expanded floating chat windows (e.g. LinkedIn InMail/messaging overlay), semantic
  // ARIA/native dialogs, non-ARIA framework portals (e.g. Luma lux-modal, Radix, Tailwind fixed
  // portals), and sibling <form> containers rendered outside the selected content root.
  const extractActiveOverlaysMarkdown = () => {
    try {
      const chatBlocks = [];
      const modalBlocks = [];
      const processedElements = new Set();

      // Collect candidates in strict priority order:
      // 1. Chat overlays -> 2. Semantic dialogs -> 3. Non-ARIA portals/fixed siblings -> 4. Standalone forms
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
        '[data-testid*="dialog"]',
        '[data-testid*="Dialog"]',
        "[data-radix-portal]",
        "[data-floating-ui-portal]",
        "[data-portal]",
      ];
      for (const sel of PORTAL_SELECTORS) pushSelectorMatches(sel, "portal");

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

        if (kind === "portal" || kind === "form") {
          // Dedicated chat selectors own chat containers so minimized chat docks are never re-parsed as forms
          if (classStr.includes("msg-overlay-container") || classStr.includes("chat-window") || classStr.includes("chat-overlay")) {
            continue;
          }
          // Never treat a selected content root or an app wrapper containing a selected content root as a modal
          if (selectedContentRoots.includes(el) || selectedContentRoots.some((r) => isAncestorOf(el, r))) {
            continue;
          }

          try {
            isFixed = window.getComputedStyle(el).position === "fixed";
          } catch (_e) {}

          if (kind === "form") {
            if (isInsideSelectedRoot) continue;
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
              /(?:modal|dialog|drawer|sheet|portal)/i.test(`${classStr} ${idStr} ${testIdStr}`);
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

        const isChatOverlay = kind === "chat" || (controlsCount < 2 && messageElements.length > 0);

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
        } else {
          // Non-chat modal / dialog / portal / form extraction: render directly as structured Markdown
          const rawContent = nodeToMarkdown(el, 0, false)
            .replace(/[ \t]+\n/g, "\n")
            .replace(/\n{3,}/g, "\n\n")
            .trim();
          const hasControls = controlsCount > 0;
          if (!rawContent || (rawContent.length < 20 && !hasControls)) continue;

          if (kind === "portal" || kind === "form") {
            if (!hasControls && isSubstantiallyCovered(rawContent, cleanMarkdown)) continue;
            // Allow fixed form portals inside a document.body fallback to be promoted when long pages risk truncation
            const protectFromTruncation = isFixed && hasControls && cleanMarkdown.length > charBudget * 0.7;
            if (isInsideSelectedRoot && isSubstantiallyCovered(rawContent, cleanMarkdown) && !protectFromTruncation) {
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
      };
    } catch (_err) {
      return { modalMarkdown: "", chatMarkdown: "" };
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
    const { modalMarkdown, chatMarkdown } = extractActiveOverlaysMarkdown();

    // 6. Universal Coverage Deduplication, Budget Protection & Section Assembly
    // Prioritize `cleanMarkdown` (live rendered DOM body) first so metadata/JSON-LD never triples
    // payload size, while reserving budget for active modals/overlays so long background pages
    // cannot truncate away active form dialogs or chat threads.
    const baseSections = [];
    if (siteName) baseSections.push(`**Site:** ${siteName}`);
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
    viewport: computeViewportMetrics(),
    form_stats: {
      total: visibleControls.length,
      filled: filledControlsCount,
      empty_required: emptyRequiredCount,
    },
    page_status: pageStatus,
    media_count: mediaCounter,
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { extractTabMarkdownReadOnly };
}
