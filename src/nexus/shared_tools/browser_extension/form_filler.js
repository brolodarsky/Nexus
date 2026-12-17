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
 */
function fillFormFieldsInFrame(fieldsMap) {
  const outcomes = {};
  if (!fieldsMap || typeof fieldsMap !== "object") {
    return outcomes;
  }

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
    if (!host || !host.shadowRoot) return false;
    const innerControls = querySelectorAllDeep(CONTROL_SELECTOR, host.shadowRoot);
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

  for (const [refId, rawValue] of Object.entries(fieldsMap)) {
    const el = refElements.get(refId);
    if (!el) continue;

    const tag = (el.tagName || "").toUpperCase();
    const label = resolveFieldLabel(el);
    const shadowHosts = getSingleControlShadowHosts(el);
    const inputType = tag === "INPUT" ? (el.getAttribute("type") || el.type || "text").toLowerCase() : "";

    // Safety Guard 1: Block forbidden input/button types (passwords, files, submit buttons)
    if (tag === "INPUT" && BLOCKED_INPUT_TYPES.has(inputType)) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason: `Input type '${inputType}' is hard-blocked from automated filling.`,
      };
      continue;
    }

    const roleAttr = (el.getAttribute && (el.getAttribute("role") || "").toLowerCase()) || "";
    const hasPopup = (el.getAttribute && (el.getAttribute("aria-haspopup") || "").toLowerCase()) || "";
    const isInteractiveAriaButton =
      ["checkbox", "radio", "switch", "combobox"].includes(roleAttr) || hasPopup === "listbox";

    if (tag === "BUTTON" && !isInteractiveAriaButton) {
      outcomes[refId] = {
        ref: refId,
        status: "blocked",
        tag,
        label,
        reason: "Button/submit elements cannot be clicked or filled by draft automation.",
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

      if (currChecked !== targetBool || hostNeedsSync) {
        if (currChecked !== targetBool) {
          if (typeof el.click === "function") {
            el.click();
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
      highlightControlAndHost(el, shadowHosts);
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
      dispatchInputAndChange(el);
      highlightControlAndHost(el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: strVal,
      };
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

    // Fill Path E: Rich contenteditable surface
    if (el.getAttribute && el.getAttribute("contenteditable") === "true") {
      const strVal = String(rawValue ?? "");
      el.textContent = strVal;
      dispatchInputAndChange(el);
      highlightControlAndHost(el, shadowHosts);
      outcomes[refId] = {
        ref: refId,
        status: "filled",
        tag,
        label,
        new_value: strVal,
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

  return outcomes;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { fillFormFieldsInFrame };
}
