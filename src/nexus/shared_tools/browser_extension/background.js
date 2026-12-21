/**
 * background.js — Manifest V3 Service Worker for the Nexus Browser Bridge.
 *
 * Architecture & Security Invariants:
 * 1. Assisted Draft Mode (No Auto-Submit): Inspects tab metadata (`chrome.tabs.query`),
 *    tab groups (`chrome.tabGroups.query`), extracts rendered DOM Markdown (with optional
 *    transient `data-nexus-ref` handles), opens/groups/closes `http(s)` tabs, and draft-fills
 *    form fields while hard-blocking passwords, payment/SSN fields, and form submission.
 * 2. Loopback-Only Transport: Connects exclusively to `ws://127.0.0.1:8000/api/browser/ws`
 *    (when the FastAPI Control Panel is running) and `ws://127.0.0.1:8765/api/browser/ws`
 *    (when `python -m nexus.shared_tools.browser_bridge` runs in standalone CLI mode).
 * 3. Zero Anti-Bot Footprint: Reads and drafts directly inside the user's real,
 *    authenticated Chrome session—generating zero extra HTTP requests to external sites.
 */

// Extension protocol/extractor version verified by `browser_bridge.py` to flag stale loaded workers
const BRIDGE_VERSION = "1.7.3";

// Storage keys persisting stable per-profile identity in `chrome.storage.local`
const STORAGE_PROFILE_ID_KEY = "nexus_profile_id";
const STORAGE_PROFILE_LABEL_KEY = "nexus_profile_label";
const MAX_PROFILE_LABEL_LEN = 64;

// Cached in-memory identity and shared initialization promise preventing concurrent UUID races on boot
let cachedProfileIdentity = null;
let profileIdentityInitPromise = null;

/**
 * Generates an RFC 4122 v4 UUID using Web Crypto when available, falling back to Math.random()
 * inside minimal Node/VM test contexts that omit `crypto.randomUUID`.
 */
function generateProfileUuid() {
  if (typeof crypto !== "undefined" && crypto && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
    const r = Math.floor(Math.random() * 16);
    const v = ch === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/**
 * Normalizes a friendly Chrome profile label, falling back to `"Profile <short-id>"` when blank.
 */
function normalizeProfileLabel(rawLabel, profileId) {
  const shortId = String(profileId || "").slice(0, 8) || "default";
  const cleaned = typeof rawLabel === "string" ? rawLabel.trim().slice(0, MAX_PROFILE_LABEL_LEN) : "";
  return cleaned || `Profile ${shortId}`;
}

/**
 * Lazily loads or initializes `{ profile_id, profile_label }` from `chrome.storage.local`.
 * Safe in Node/VM tests where `chrome.storage.local` is omitted.
 */
async function getOrCreateProfileIdentity() {
  if (cachedProfileIdentity) {
    return { ...cachedProfileIdentity };
  }
  if (profileIdentityInitPromise) {
    const resolved = await profileIdentityInitPromise;
    return { ...resolved };
  }

  profileIdentityInitPromise = (async () => {
    const storageLocal =
      typeof chrome !== "undefined" && chrome && chrome.storage && chrome.storage.local
        ? chrome.storage.local
        : null;

    let stored = {};
    if (storageLocal && typeof storageLocal.get === "function") {
      try {
        stored = (await storageLocal.get([STORAGE_PROFILE_ID_KEY, STORAGE_PROFILE_LABEL_KEY])) || {};
      } catch (_err) {
        stored = {};
      }
    }

    let profileId =
      typeof stored[STORAGE_PROFILE_ID_KEY] === "string" && stored[STORAGE_PROFILE_ID_KEY].trim()
        ? stored[STORAGE_PROFILE_ID_KEY].trim()
        : "";
    let needsPersist = false;

    if (!profileId) {
      profileId = generateProfileUuid();
      needsPersist = true;
    }

    const rawLabel =
      typeof stored[STORAGE_PROFILE_LABEL_KEY] === "string" ? stored[STORAGE_PROFILE_LABEL_KEY] : "";
    const profileLabel = normalizeProfileLabel(rawLabel, profileId);
    if (!rawLabel.trim()) {
      needsPersist = true;
    }

    if (needsPersist && storageLocal && typeof storageLocal.set === "function") {
      try {
        await storageLocal.set({
          [STORAGE_PROFILE_ID_KEY]: profileId,
          [STORAGE_PROFILE_LABEL_KEY]: profileLabel,
        });
      } catch (_err) {}
    }

    cachedProfileIdentity = { profile_id: profileId, profile_label: profileLabel };
    return cachedProfileIdentity;
  })();

  try {
    const resolved = await profileIdentityInitPromise;
    return { ...resolved };
  } finally {
    profileIdentityInitPromise = null;
  }
}

/**
 * Updates and persists the friendly Chrome profile label in `chrome.storage.local`.
 */
async function setProfileLabel(rawLabel) {
  const current = await getOrCreateProfileIdentity();
  const nextLabel = normalizeProfileLabel(rawLabel, current.profile_id);
  const storageLocal =
    typeof chrome !== "undefined" && chrome && chrome.storage && chrome.storage.local
      ? chrome.storage.local
      : null;

  if (storageLocal && typeof storageLocal.set === "function") {
    await storageLocal.set({
      [STORAGE_PROFILE_ID_KEY]: current.profile_id,
      [STORAGE_PROFILE_LABEL_KEY]: nextLabel,
    });
  }

  cachedProfileIdentity = { profile_id: current.profile_id, profile_label: nextLabel };
  return { ...cachedProfileIdentity };
}

// Load modular injected frame handlers into the classic MV3 service worker global scope
// (falling back to CommonJS `require` when exercised inside Node.js unit tests).
if (typeof importScripts === "function") {
  importScripts("dom_extractor.js", "tab_actions.js", "form_filler.js");
} else if (typeof require === "function") {
  Object.assign(
    globalThis,
    require("./dom_extractor.js"),
    require("./tab_actions.js"),
    require("./form_filler.js")
  );
}

// Hard bounds preventing runaway tab opening, mass tab closing, scrolling, or massive form-fill payloads
const MAX_OPEN_TABS = 10;
const MAX_CLOSE_TABS = 20;
const MAX_FILL_FIELDS = 50;
const MAX_SCROLL_PASSES = 10;
const VALID_SCROLL_DIRECTIONS = new Set(["up", "down", "top", "bottom"]);
// Chrome Tab Group color enum accepted by `chrome.tabGroups.update`
const VALID_GROUP_COLORS = new Set(["grey", "blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange"]);

// Loopback WebSocket endpoints:
// - 8000: Primary Nexus FastAPI backend (`start.ps1`)
// - 8765: Ephemeral standalone CLI listener (`python -m nexus.shared_tools.browser_bridge`)
const ENDPOINTS = {
  api: "ws://127.0.0.1:8000/api/browser/ws",
  cli: "ws://127.0.0.1:8765/api/browser/ws",
};

// Lightweight HTTP probe URLs checked via `fetch()` before constructing `new WebSocket(...)`
// so Chrome never logs `WebSocket connection to 'ws://...' failed: net::ERR_CONNECTION_REFUSED`
// in `chrome://extensions` Errors when an endpoint is offline.
const PROBE_URLS = {
  api: "http://127.0.0.1:8000/api/browser/status",
  cli: "http://127.0.0.1:8765/api/browser/status",
};

// Map holding active WebSocket instances keyed by endpoint name ("api" | "cli")
const sockets = {
  api: null,
  cli: null,
};

// In-flight HTTP probe guards keyed by endpoint name ("api" | "cli")
const probing = {
  api: false,
  cli: false,
};

// Guard flag preventing duplicate concurrent offscreen document creation calls
let creatingOffscreen = false;

/**
 * Ensures the hidden offscreen document (`offscreen.html`) exists so its 2-second
 * heartbeat keeps this Manifest V3 service worker awake across idle periods.
 */
async function ensureOffscreenDocument() {
  if (creatingOffscreen) return;
  try {
    // chrome.runtime.getContexts queries active extension contexts (Chrome 116+)
    if (chrome.runtime.getContexts) {
      const existing = await chrome.runtime.getContexts({
        contextTypes: ["OFFSCREEN_DOCUMENT"],
      });
      if (existing && existing.length > 0) return;
    }
    creatingOffscreen = true;
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["BLOBS"],
      justification: "Keep local WebSocket bridge responsive for Nexus Agentic Engine CLI and API queries.",
    });
  } catch (_err) {
    // Ignore error if an offscreen document already exists
  } finally {
    creatingOffscreen = false;
  }
}

/**
 * Probes and establishes a WebSocket connection to a local Nexus endpoint ("api" or "cli")
 * if not already connected or connecting.
 *
 * By verifying the endpoint is reachable over HTTP (`fetch(PROBE_URLS[key])`) inside a
 * `try / catch` block before calling `new WebSocket(url)`, we prevent Chromium's C++
 * WebSocket handshake layer from logging `net::ERR_CONNECTION_REFUSED` into the
 * `chrome://extensions` Error console when a local listener is offline.
 *
 * @param {"api" | "cli"} key - Endpoint key from ENDPOINTS
 * @returns {Promise<boolean>} True if already connected or probe succeeded
 */
async function connectEndpoint(key) {
  const existing = sockets[key];
  // WebSocket.OPEN === 1, WebSocket.CONNECTING === 0
  if (existing && (existing.readyState === WebSocket.OPEN || existing.readyState === WebSocket.CONNECTING)) {
    return true;
  }
  if (probing[key]) {
    return false;
  }

  probing[key] = true;
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 800);
    try {
      const res = await fetch(PROBE_URLS[key], {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      });
      if (!res.ok) {
        return false;
      }
    } finally {
      clearTimeout(timer);
    }
  } catch (_err) {
    // Endpoint is offline; return cleanly without invoking `new WebSocket(url)`
    return false;
  } finally {
    probing[key] = false;
  }

  // Re-check socket state after async probe completes
  const afterProbe = sockets[key];
  if (afterProbe && (afterProbe.readyState === WebSocket.OPEN || afterProbe.readyState === WebSocket.CONNECTING)) {
    return true;
  }

  const url = ENDPOINTS[key];
  let ws;
  try {
    ws = new WebSocket(url);
  } catch (_err) {
    return false;
  }

  sockets[key] = ws;

  ws.onopen = async () => {
    await sendHello(ws, key);
  };

  ws.onmessage = async (event) => {
    // Parse incoming JSON command from Nexus Python backend/CLI
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch (_err) {
      return;
    }

    const requestId = payload.request_id || null;
    const action = payload.action || "";

    try {
      if (action === "ping") {
        const [summary, identity] = await Promise.all([getQuickCounts(), getOrCreateProfileIdentity()]);
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data: {
            status: "ok",
            mode: "assisted_draft",
            bridge_version: BRIDGE_VERSION,
            profile_id: identity.profile_id,
            profile_label: identity.profile_label,
            user_agent: navigator.userAgent,
            tab_count: summary.tabCount,
            group_count: summary.groupCount,
            timestamp: Date.now(),
          },
        });
      } else if (action === "list_tabs") {
        const data = await handleListTabs(payload.params || {});
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data,
        });
      } else if (action === "read_tabs") {
        const data = await handleReadTabs(payload.params || {});
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data,
        });
      } else if (action === "open_tabs") {
        const data = await handleOpenTabs(payload.params || {});
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data,
        });
      } else if (action === "close_tabs") {
        const data = await handleCloseTabs(payload.params || {});
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data,
        });
      } else if (action === "fill_form") {
        const data = await handleFillForm(payload.params || {});
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data,
        });
      } else {
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: false,
          error: `Unsupported action: '${action}'. Allowed actions: ping, list_tabs, read_tabs, open_tabs, close_tabs, fill_form.`,
        });
      }
    } catch (err) {
      safeSend(ws, {
        type: "response",
        request_id: requestId,
        ok: false,
        error: err && err.message ? err.message : String(err),
      });
    }
  };

  ws.onerror = () => {
    // Silently close when local server is not running; keepalive loop will retry
    try {
      ws.close();
    } catch (_e) {}
  };

  ws.onclose = () => {
    if (sockets[key] === ws) {
      sockets[key] = null;
    }
  };

  return true;
}

/**
 * Safely serializes and sends a JSON message over an open WebSocket.
 */
function safeSend(ws, obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    try {
      ws.send(JSON.stringify(obj));
    } catch (_err) {}
  }
}

/**
 * Sends a `hello` handshake payload over an open WebSocket with current profile identity and counts.
 */
async function sendHello(ws, key) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const [summary, identity] = await Promise.all([getQuickCounts(), getOrCreateProfileIdentity()]);
  safeSend(ws, {
    type: "hello",
    bridge_version: BRIDGE_VERSION,
    mode: "assisted_draft",
    endpoint: key,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    user_agent: navigator.userAgent,
    tab_count: summary.tabCount,
    group_count: summary.groupCount,
    timestamp: Date.now(),
  });
}

/**
 * Maintains connection to the primary API (`8000`) loopback socket, falling back to the
 * standalone CLI (`8765`) socket only when port `8000` is offline. When `8000` is already
 * open, skips all probes to port `8765` because `browser_bridge.py` routes CLI commands
 * through the active FastAPI relay on port `8000`.
 */
async function ensureConnections() {
  ensureOffscreenDocument();

  const identity = await getOrCreateProfileIdentity();

  // Send a lightweight heartbeat over any already-open socket to prevent idle socket drops
  for (const key of ["api", "cli"]) {
    const ws = sockets[key];
    if (ws && ws.readyState === WebSocket.OPEN) {
      safeSend(ws, {
        type: "heartbeat",
        bridge_version: BRIDGE_VERSION,
        profile_id: identity.profile_id,
        profile_label: identity.profile_label,
        timestamp: Date.now(),
      });
    }
  }

  // If the primary FastAPI bridge (`8000`) is already connected or connects now, do not poll `8765`
  const apiReady = await connectEndpoint("api");
  if (!apiReady) {
    await connectEndpoint("cli");
  }
}

/**
 * Returns fast tab and tab-group counts for status handshakes and popup UI.
 */
async function getQuickCounts() {
  try {
    const [tabs, groups] = await Promise.all([
      chrome.tabs.query({}),
      chrome.tabGroups ? chrome.tabGroups.query({}) : Promise.resolve([]),
    ]);
    return { tabCount: tabs.length, groupCount: groups.length };
  } catch (_err) {
    return { tabCount: 0, groupCount: 0 };
  }
}

/**
 * Queries all Chrome tabs and Tab Groups, joining each tab with its group title and color.
 *
 * @param {Object} params
 * @param {string} [params.group_name] - Optional case-insensitive substring or exact match on Tab Group name
 * @param {string} [params.query] - Optional case-insensitive substring filter on tab title or URL
 * @param {boolean} [params.active_only] - If true, only return the active tab(s)
 */
async function handleListTabs(params = {}) {
  const [rawTabs, rawGroups] = await Promise.all([
    chrome.tabs.query({}),
    chrome.tabGroups ? chrome.tabGroups.query({}) : Promise.resolve([]),
  ]);

  // Build lookup dictionary: groupId (number) -> group metadata object
  const groupMap = new Map();
  for (const g of rawGroups) {
    groupMap.set(g.id, {
      group_id: g.id,
      title: g.title || "(Untitled Group)",
      color: g.color || "grey",
      collapsed: Boolean(g.collapsed),
      window_id: g.windowId,
    });
  }

  const groupFilter = (params.group_name || "").trim().toLowerCase();
  const queryFilter = (params.query || "").trim().toLowerCase();
  const activeOnly = Boolean(params.active_only);

  // Enrich each tab with its Tab Group metadata and apply optional filters
  const enrichedTabs = [];
  const groupCounts = new Map();

  for (const t of rawTabs) {
    const hasGroup = typeof t.groupId === "number" && t.groupId >= 0 && groupMap.has(t.groupId);
    const groupInfo = hasGroup ? groupMap.get(t.groupId) : null;

    if (groupInfo) {
      groupCounts.set(groupInfo.group_id, (groupCounts.get(groupInfo.group_id) || 0) + 1);
    }

    const tabRecord = {
      tab_id: t.id,
      window_id: t.windowId,
      index: t.index,
      title: t.title || "(Untitled Tab)",
      url: t.url || "",
      active: Boolean(t.active),
      pinned: Boolean(t.pinned),
      discarded: Boolean(t.discarded),
      status: t.status || "complete",
      group_id: groupInfo ? groupInfo.group_id : -1,
      group_title: groupInfo ? groupInfo.title : null,
      group_color: groupInfo ? groupInfo.color : null,
      group_collapsed: groupInfo ? groupInfo.collapsed : null,
    };

    // Filter 1: active_only
    if (activeOnly && !tabRecord.active) {
      continue;
    }

    // Filter 2: group_name (matches group_title case-insensitively)
    if (groupFilter) {
      const gTitle = (tabRecord.group_title || "").toLowerCase();
      if (!gTitle || (!gTitle.includes(groupFilter) && gTitle !== groupFilter)) {
        continue;
      }
    }

    // Filter 3: query (matches tab title, URL, or group title)
    if (queryFilter) {
      const haystack = `${tabRecord.title} ${tabRecord.url} ${tabRecord.group_title || ""}`.toLowerCase();
      if (!haystack.includes(queryFilter)) {
        continue;
      }
    }

    enrichedTabs.push(tabRecord);
  }

  const identity = await getOrCreateProfileIdentity();
  // Build summary array of all Chrome Tab Groups currently open
  const groupsSummary = Array.from(groupMap.values()).map((g) => ({
    ...g,
    tab_count: groupCounts.get(g.group_id) || 0,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
  }));

  return {
    bridge_version: BRIDGE_VERSION,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    groups: groupsSummary,
    tabs: enrichedTabs.map((tab) => ({
      ...tab,
      profile_id: identity.profile_id,
      profile_label: identity.profile_label,
    })),
    total_open_tabs: rawTabs.length,
    matched_tabs: enrichedTabs.length,
  };
}

/**
 * Resolves target tabs (by `tab_ids`, `group_name`, `query`, or `active_only`) and runs
 * `extractTabMarkdownReadOnly` (imported from `dom_extractor.js`) in each tab concurrently.
 */
async function handleReadTabs(params = {}) {
  const maxChars = typeof params.max_chars === "number" && params.max_chars > 0 ? params.max_chars : 20000;
  const includeRefs = Boolean(params.include_refs);
  const selector = typeof params.selector === "string" && params.selector.trim() ? params.selector.trim() : null;
  const textFilter =
    typeof params.text_filter === "string" && params.text_filter.trim() ? params.text_filter.trim() : null;
  const navigateUrl = typeof params.navigate_url === "string" && params.navigate_url.trim() ? params.navigate_url.trim() : null;
  const hoverRef = typeof params.hover_ref === "string" && params.hover_ref.trim() ? params.hover_ref.trim() : null;
  const clickRef = typeof params.click_ref === "string" && params.click_ref.trim() ? params.click_ref.trim() : null;
  const rawScrollDir = typeof params.scroll_direction === "string" ? params.scroll_direction.trim().toLowerCase() : "";
  const rawScrollPasses = Number(params.scroll_passes || 0);
  const scrollPasses = Number.isFinite(rawScrollPasses) ? Math.min(MAX_SCROLL_PASSES, Math.max(0, Math.trunc(rawScrollPasses))) : 0;
  const scrollDirection = rawScrollDir || (scrollPasses > 0 ? "down" : "");
  if (scrollDirection && !VALID_SCROLL_DIRECTIONS.has(scrollDirection)) {
    throw new Error(`Invalid scroll_direction '${scrollDirection}'. Allowed: up, down, top, bottom.`);
  }
  const effectiveScrollPasses = scrollDirection ? Math.max(1, scrollPasses || 1) : 0;
  const saveMedia = Boolean(params.save_media);

  const requestedIds = Array.isArray(params.tab_ids)
    ? params.tab_ids.map((id) => Number(id)).filter((id) => !Number.isNaN(id))
    : [];

  // Reuse handleListTabs to get full tab + group metadata
  const listed = await handleListTabs({
    group_name: params.group_name,
    query: params.query,
    active_only: params.active_only,
  });

  let targetTabs = listed.tabs;
  if (requestedIds.length > 0) {
    const idSet = new Set(requestedIds);
    targetTabs = targetTabs.filter((t) => idSet.has(t.tab_id));
  } else if (!params.group_name && !params.query && !params.active_only) {
    // Safety default: if caller gave no filter at all, read only the active tab in the current window
    targetTabs = targetTabs.filter((t) => t.active);
  }

  if ((navigateUrl || hoverRef || clickRef) && targetTabs.length !== 1) {
    throw new Error(
      `\`navigate_url\`, \`hover_ref\`, and \`click_ref\` require targeting exactly 1 tab (matched ${targetTabs.length}). Pass \`tab_ids=[...]\`.`
    );
  }

  // Extract content from each target tab in parallel
  const results = await Promise.all(
    targetTabs.map(async (tab) => {
      let currentTab = tab;
      let url = currentTab.url || "";
      // Chrome blocks script injection on internal chrome://, edge://, and Chrome Web Store pages
      if (
        !url ||
        url.startsWith("chrome://") ||
        url.startsWith("chrome-extension://") ||
        url.startsWith("edge://") ||
        url.startsWith("about:")
      ) {
        return {
          ...currentTab,
          ok: false,
          error: `Cannot extract DOM from restricted browser URL: ${url || "(empty)"}`,
          markdown: "",
          char_count: 0,
          truncated: false,
        };
      }

      try {
        // Optional Phase A: Navigate single target tab to an explicit HTTP(S) URL (same-origin enforced on pinned tabs)
        if (navigateUrl) {
          let parsedNav;
          try {
            parsedNav = new URL(navigateUrl);
          } catch (_e) {
            throw new Error(`Invalid navigate_url '${navigateUrl}'.`);
          }
          if (parsedNav.protocol !== "http:" && parsedNav.protocol !== "https:") {
            throw new Error(`Rejected non-HTTP(S) navigate_url '${navigateUrl}'.`);
          }
          if (currentTab.pinned) {
            const origOrigin = new URL(url).origin;
            if (parsedNav.origin !== origOrigin) {
              throw new Error(
                `Refused cross-origin navigation on pinned tab [${currentTab.tab_id}] (${origOrigin} -> ${parsedNav.origin}).`
              );
            }
          }
          await chrome.tabs.update(currentTab.tab_id, { url: parsedNav.toString() });
          await waitForTabAndSpaReady(currentTab.tab_id, 5000);
          try {
            const refreshed = await chrome.tabs.get(currentTab.tab_id);
            if (refreshed) {
              currentTab = {
                ...currentTab,
                title: refreshed.title || currentTab.title,
                url: refreshed.url || parsedNav.toString(),
                status: refreshed.status || currentTab.status,
              };
              url = currentTab.url;
            }
          } catch (_e) {}
        } else if (currentTab.status === "loading" || /messages\.google\.com\/web/i.test(url)) {
          // Wait briefly for loading tabs or live messaging SPAs to hydrate threads
          await waitForTabAndSpaReady(currentTab.tab_id, 3500);
        }

        // Optional Phase B1: Guarded hover action to reveal JS-driven flyout submenus or collapsed-rail tooltips
        let hoverOutcome = null;
        if (hoverRef) {
          let hoverInjections = [];
          try {
            hoverInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id, allFrames: true },
              func: hoverElementByRefInFrame,
              args: [hoverRef],
            });
          } catch (_e) {
            hoverInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id },
              func: hoverElementByRefInFrame,
              args: [hoverRef],
            });
          }
          const matchedHover = Array.isArray(hoverInjections)
            ? hoverInjections.map((r) => r && r.result).find((res) => res && res.found)
            : null;
          hoverOutcome = matchedHover || {
            found: false,
            ref: hoverRef,
            status: "not_found",
            reason: "Element ref not found in live DOM (re-run read_browser_tabs with include_refs=True).",
          };
          if (hoverOutcome.status === "hovered") {
            // Give React/AntD/Vue flyout portals and tooltip overlays time to mount before click/extraction
            await new Promise((resolve) => setTimeout(resolve, 450));
          }
        }

        // Optional Phase B2: Guarded non-destructive click action on a transient ref stamped by `include_refs=True`
        let clickOutcome = null;
        if (clickRef) {
          let clickInjections = [];
          try {
            clickInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id, allFrames: true },
              func: clickElementByRefInFrame,
              args: [clickRef],
            });
          } catch (_e) {
            clickInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id },
              func: clickElementByRefInFrame,
              args: [clickRef],
            });
          }
          const matchedClick = Array.isArray(clickInjections)
            ? clickInjections.map((r) => r && r.result).find((res) => res && res.found)
            : null;
          clickOutcome = matchedClick || {
            found: false,
            ref: clickRef,
            status: "not_found",
            reason: "Element ref not found in live DOM (re-run read_browser_tabs with include_refs=True).",
          };
          if (clickOutcome.status === "clicked") {
            await new Promise((resolve) => setTimeout(resolve, 600));
            await waitForTabAndSpaReady(currentTab.tab_id, 2500);
            try {
              const refreshed = await chrome.tabs.get(currentTab.tab_id);
              if (refreshed) {
                currentTab = {
                  ...currentTab,
                  title: refreshed.title || currentTab.title,
                  url: refreshed.url || currentTab.url,
                };
              }
            } catch (_e) {}
          }
        }

        // Optional Phase C: Scroll active container (`up`, `down`, `top`, `bottom`) before DOM extraction
        let scrollOutcome = null;
        if (scrollDirection && effectiveScrollPasses > 0) {
          try {
            const scrollInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id },
              func: scrollTabViewportInFrame,
              args: [scrollDirection, effectiveScrollPasses],
            });
            if (Array.isArray(scrollInjections) && scrollInjections[0] && scrollInjections[0].result) {
              scrollOutcome = scrollInjections[0].result;
            }
          } catch (_scrollErr) {}
        }

        let injectionResults;
        try {
          // Inject across all frames to capture embedded application forms (Greenhouse/Lever/Typeform/Luma)
          injectionResults = await chrome.scripting.executeScript({
            target: { tabId: currentTab.tab_id, allFrames: true },
            func: extractTabMarkdownReadOnly,
            args: [maxChars, includeRefs, selector, textFilter],
          });
        } catch (_allFramesErr) {
          // Fall back to top frame if an iframe policy rejects allFrames injection
          injectionResults = await chrome.scripting.executeScript({
            target: { tabId: currentTab.tab_id },
            func: extractTabMarkdownReadOnly,
            args: [maxChars, includeRefs, selector, textFilter],
          });
        }

        const validFrames = Array.isArray(injectionResults)
          ? injectionResults.filter((r) => r && r.result)
          : [];
        if (validFrames.length === 0) {
          return {
            ...currentTab,
            ok: false,
            error: "Script injection returned empty result (tab may be unloaded or discarded).",
            markdown: "",
            char_count: 0,
            truncated: false,
          };
        }

        const primaryFrame =
          validFrames.find((r) => r.frameId === 0) ||
          validFrames.find((r) => !r.result.is_subframe) ||
          validFrames[0];
        const first = primaryFrame.result;

        if (first.selector_error) {
          return {
            ...currentTab,
            ok: false,
            error: first.selector_error,
            markdown: "",
            char_count: 0,
            truncated: false,
          };
        }

        // Merge meaningful subframes while ignoring tiny/empty tracker frames
        const subframeSections = [];
        for (const r of validFrames) {
          if (r === primaryFrame) continue;
          const sub = r.result;
          if (selector && sub.selector_matched === 0) continue;
          const subMd = (sub.markdown || "").trim();
          if (!subMd) continue;
          if (!selector && !sub.has_form_controls && subMd.length < 120) continue;
          const frameLabel = sub.title || sub.url || `frame ${r.frameId ?? "?"}`;
          subframeSections.push(`---\n## Embedded Frame (${frameLabel})\n\n${subMd}`);
        }

        let mergedMarkdown = first.markdown || "";
        if (selector && first.selector_matched === 0 && subframeSections.length > 0) {
          // Subframe matched the CSS selector cleanly; drop the top-frame empty-match notice
          mergedMarkdown = "";
        }
        let totalCharCount =
          selector && first.selector_matched === 0 && subframeSections.length > 0
            ? 0
            : first.char_count || mergedMarkdown.length;
        let isTruncated = Boolean(first.truncated);

        if (subframeSections.length > 0) {
          const combinedFrames = subframeSections.join("\n\n");
          totalCharCount += combinedFrames.length + 2;
          if (mergedMarkdown.length + combinedFrames.length + 2 <= maxChars) {
            mergedMarkdown = mergedMarkdown ? `${mergedMarkdown}\n\n${combinedFrames}` : combinedFrames;
          } else {
            isTruncated = true;
            const frameBudget = Math.min(
              combinedFrames.length,
              Math.max(Math.floor(maxChars * 0.6), maxChars - Math.min(mergedMarkdown.length, Math.floor(maxChars * 0.4)))
            );
            const primaryBudget = Math.max(0, maxChars - frameBudget - 95);
            const keptPrimary = primaryBudget > 0 ? mergedMarkdown.slice(0, primaryBudget).trimEnd() : "";
            const notice = `... [Primary frame truncated to preserve embedded frame content; ${totalCharCount} total chars]`;
            mergedMarkdown = [keptPrimary, notice, combinedFrames.slice(0, frameBudget)].filter(Boolean).join("\n\n");
          }
        }

        // Merge embedded document metadata across primary frame and subframes (deduplicated by kind|url)
        const mergedEmbeddedDocs = [];
        const seenDocKeys = new Set();
        for (const r of validFrames) {
          const docs = r.result && Array.isArray(r.result.embedded_documents) ? r.result.embedded_documents : [];
          for (const d of docs) {
            if (!d || typeof d !== "object" || !d.url) continue;
            const dKey = `${d.kind || ""}|${d.url}`;
            if (seenDocKeys.has(dKey)) continue;
            seenDocKeys.add(dKey);
            mergedEmbeddedDocs.push(d);
          }
        }
        const totalMediaCount = validFrames.reduce((sum, r) => sum + Number((r.result && r.result.media_count) || 0), 0);

        // Optional Phase D: Fetch stamped `data-nexus-media-id` blob/data/http bytes across frames
        let mediaItems = [];
        const mediaErrors = [];
        const capturedUrls = new Set();
        if (saveMedia && totalMediaCount > 0) {
          let mediaInjections = [];
          try {
            mediaInjections = await chrome.scripting.executeScript({
              target: { tabId: currentTab.tab_id, allFrames: true },
              func: extractStampedMediaBlobsInFrame,
              args: [8, 15 * 1024 * 1024, true],
            });
          } catch (_allMediaErr) {
            try {
              mediaInjections = await chrome.scripting.executeScript({
                target: { tabId: currentTab.tab_id },
                func: extractStampedMediaBlobsInFrame,
                args: [8, 15 * 1024 * 1024, true],
              });
            } catch (_topMediaErr) {}
          }
          if (Array.isArray(mediaInjections)) {
            for (const inj of mediaInjections) {
              const res = inj && inj.result;
              if (Array.isArray(res)) {
                for (const item of res) {
                  if (mediaItems.length < 8) mediaItems.push(item);
                }
              } else if (res && typeof res === "object") {
                if (Array.isArray(res.items)) {
                  for (const item of res.items) {
                    if (mediaItems.length < 8) mediaItems.push(item);
                  }
                }
                if (Array.isArray(res.errors)) {
                  for (const errItem of res.errors) {
                    if (mediaErrors.length < 8) mediaErrors.push(errItem);
                  }
                }
              }
            }
          }
          for (const d of mergedEmbeddedDocs) {
            if (d.media_id && mediaItems.some((mi) => mi && mi.media_id === d.media_id)) {
              capturedUrls.add(d.url);
            }
          }
        }

        // Optional Phase D2: Read-only SW fetch fallback for uncaptured HTTP(S) PDF viewer routes (e.g. Chrome's
        // opaque native PDF viewer on `/file.pdf` or `/view-document/` iframes blocked by CORS in page world).
        // Bounded to 3 PDFs, 15 MiB each, validated HTTP(S) only, returned exclusively over loopback WS.
        if (saveMedia && mergedEmbeddedDocs.length > 0 && mediaItems.length < 8 && typeof fetch === "function") {
          let pdfFallbackAttempts = 0;
          const MAX_BYTES = 15 * 1024 * 1024;
          for (const docItem of mergedEmbeddedDocs) {
            if (pdfFallbackAttempts >= 3 || mediaItems.length >= 8) break;
            if (!docItem || !docItem.is_pdf_like || !docItem.url || capturedUrls.has(docItem.url)) continue;
            if (!/^https?:\/\//i.test(docItem.url)) continue;
            pdfFallbackAttempts += 1;
            try {
              const resp = await fetch(docItem.url, { credentials: "include" });
              if (!resp.ok) {
                mediaErrors.push({ media_id: docItem.media_id || `doc_${pdfFallbackAttempts}`, url: docItem.url, reason: `HTTP ${resp.status} while fetching PDF document.` });
                continue;
              }
              const ct = String((resp.headers && resp.headers.get && resp.headers.get("content-type")) || "").split(";")[0].trim().toLowerCase();
              const buf = await resp.arrayBuffer();
              const bytes = new Uint8Array(buf);
              const hasPdfMagic =
                bytes.length >= 5 &&
                bytes[0] === 0x25 && // %
                bytes[1] === 0x50 && // P
                bytes[2] === 0x44 && // D
                bytes[3] === 0x46 && // F
                bytes[4] === 0x2d;   // -
              if (!ct.includes("pdf") && !hasPdfMagic) {
                continue;
              }
              if (bytes.length < 64 || bytes.length > MAX_BYTES) {
                mediaErrors.push({ media_id: docItem.media_id || `doc_${pdfFallbackAttempts}`, url: docItem.url, reason: `PDF size (${bytes.length} bytes) outside allowed bounds.` });
                continue;
              }
              let binary = "";
              for (let i = 0; i < bytes.length; i += 0x8000) {
                binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
              }
              mediaItems.push({
                media_id: docItem.media_id || `doc_${pdfFallbackAttempts}`,
                kind: "document",
                mime_type: "application/pdf",
                byte_length: bytes.length,
                alt: docItem.title || "Embedded PDF Document",
                base64_data: btoa(binary),
              });
              capturedUrls.add(docItem.url);
            } catch (pdfErr) {
              mediaErrors.push({
                media_id: docItem.media_id || `doc_${pdfFallbackAttempts}`,
                url: docItem.url,
                reason: (pdfErr && pdfErr.message) || "Service worker PDF fetch failed.",
              });
            }
          }
        }

        return {
          ...currentTab,
          title: first.title || currentTab.title,
          url: first.url || currentTab.url,
          ok: true,
          markdown: mergedMarkdown,
          char_count: totalCharCount,
          unfiltered_char_count: first.unfiltered_char_count || null,
          slice_filter: first.slice_filter || null,
          truncated: isTruncated,
          include_refs: includeRefs,
          viewport: first.viewport || null,
          form_stats: first.form_stats || null,
          page_status: first.page_status || "ok",
          hover_outcome: hoverOutcome,
          click_outcome: clickOutcome,
          scroll_outcome: scrollOutcome,
          embedded_documents: mergedEmbeddedDocs,
          media_items: mediaItems,
          media_errors: mediaErrors,
          error: null,
        };
      } catch (err) {
        return {
          ...currentTab,
          ok: false,
          error: err && err.message ? err.message : String(err),
          markdown: "",
          char_count: 0,
          truncated: false,
        };
      }
    })
  );

  const identity = await getOrCreateProfileIdentity();
  return {
    bridge_version: BRIDGE_VERSION,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    requested_count: targetTabs.length,
    succeeded_count: results.filter((r) => r.ok).length,
    tabs: results,
  };
}

/**
 * Opens 1-10 validated `http(s)` URLs in Chrome tabs and optionally places them into a Chrome Tab Group.
 *
 * @param {Object} params
 * @param {string[]} params.urls - Bounded list of `http://` or `https://` URLs
 * @param {string} [params.group_name] - Optional Tab Group title (reuses existing group in window if found)
 * @param {string} [params.group_color="blue"] - Tab Group badge color
 * @param {boolean} [params.activate_first=false] - Focus the first opened tab
 */
async function handleOpenTabs(params = {}) {
  const rawUrls = Array.isArray(params.urls) ? params.urls : [];
  if (rawUrls.length === 0) {
    throw new Error("Provide at least 1 URL in `urls`.");
  }
  if (rawUrls.length > MAX_OPEN_TABS) {
    throw new Error(`Cannot open more than ${MAX_OPEN_TABS} tabs per call (received ${rawUrls.length}).`);
  }

  // Validate every URL strictly as http/https before creating any tab
  const validUrls = [];
  for (const raw of rawUrls) {
    const str = String(raw || "").trim();
    let parsed;
    try {
      parsed = new URL(str);
    } catch (_e) {
      throw new Error(`Invalid URL: '${str}'.`);
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error(`Rejected non-HTTP(S) URL '${str}'. Only http:// and https:// URLs are permitted.`);
    }
    validUrls.push(parsed.toString());
  }

  let targetWindowId;
  try {
    const win = await chrome.windows.getLastFocused({ windowTypes: ["normal"] });
    if (win && typeof win.id === "number") {
      targetWindowId = win.id;
    }
  } catch (_e) {}

  const createdTabs = [];
  const activateFirst = Boolean(params.activate_first);
  for (let idx = 0; idx < validUrls.length; idx += 1) {
    const createOpts = {
      url: validUrls[idx],
      active: activateFirst && idx === 0,
    };
    if (typeof targetWindowId === "number") {
      createOpts.windowId = targetWindowId;
    }
    const created = await chrome.tabs.create(createOpts);
    createdTabs.push(created);
  }

  let groupId = null;
  let resolvedGroupTitle = null;
  let resolvedGroupColor = null;
  const rawGroupName = typeof params.group_name === "string" ? params.group_name.trim() : "";

  if (rawGroupName && createdTabs.length > 0 && chrome.tabs && typeof chrome.tabs.group === "function") {
    const tabIds = createdTabs.map((t) => t.id).filter((id) => typeof id === "number");
    const winId = typeof createdTabs[0].windowId === "number" ? createdTabs[0].windowId : targetWindowId;
    const desiredColor = VALID_GROUP_COLORS.has(String(params.group_color || "").toLowerCase())
      ? String(params.group_color).toLowerCase()
      : "blue";

    let existingGroup = null;
    if (chrome.tabGroups && typeof chrome.tabGroups.query === "function") {
      try {
        const groups = await chrome.tabGroups.query(typeof winId === "number" ? { windowId: winId } : {});
        existingGroup =
          groups.find((g) => (g.title || "").trim().toLowerCase() === rawGroupName.toLowerCase()) || null;
      } catch (_e) {}
    }

    if (existingGroup) {
      groupId = await chrome.tabs.group({ groupId: existingGroup.id, tabIds });
      resolvedGroupTitle = existingGroup.title || rawGroupName;
      resolvedGroupColor = existingGroup.color || desiredColor;
    } else {
      const groupOpts = typeof winId === "number" ? { tabIds, createProperties: { windowId: winId } } : { tabIds };
      groupId = await chrome.tabs.group(groupOpts);
      if (chrome.tabGroups && typeof chrome.tabGroups.update === "function") {
        const updated = await chrome.tabGroups.update(groupId, {
          title: rawGroupName,
          color: desiredColor,
        });
        resolvedGroupTitle = (updated && updated.title) || rawGroupName;
        resolvedGroupColor = (updated && updated.color) || desiredColor;
      } else {
        resolvedGroupTitle = rawGroupName;
        resolvedGroupColor = desiredColor;
      }
    }
  }

  const identity = await getOrCreateProfileIdentity();
  return {
    bridge_version: BRIDGE_VERSION,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    opened_count: createdTabs.length,
    group_id: groupId,
    group_title: resolvedGroupTitle,
    group_color: resolvedGroupColor,
    tabs: createdTabs.map((t) => ({
      tab_id: t.id,
      window_id: t.windowId,
      title: t.title || t.pendingUrl || t.url || "",
      url: t.pendingUrl || t.url || "",
      active: Boolean(t.active),
      profile_id: identity.profile_id,
      profile_label: identity.profile_label,
    })),
  };
}

/**
 * Polls `chrome.tabs.get` and `checkSpaDomReadyInFrame` (imported from `tab_actions.js`)
 * until an opened/navigated SPA settles or `maxWaitMs` elapses.
 */
async function waitForTabAndSpaReady(tabId, maxWaitMs = 4000) {
  const deadline = Date.now() + Math.max(500, Number(maxWaitMs) || 4000);
  while (Date.now() < deadline) {
    try {
      const tabInfo = await chrome.tabs.get(tabId);
      if (tabInfo && tabInfo.status === "complete") {
        try {
          const probe = await chrome.scripting.executeScript({
            target: { tabId },
            func: checkSpaDomReadyInFrame,
          });
          if (Array.isArray(probe) && probe[0] && probe[0].result && probe[0].result.ready) {
            return true;
          }
        } catch (_probeErr) {
          return true;
        }
      }
    } catch (_tabErr) {
      return false;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  return false;
}

/**
 * Closes 1-20 explicit Chrome tabs by integer `tab_id` while protecting pinned tabs by default.
 *
 * Signature & Parameters:
 * - `async function`: Returns a Promise that resolves once all target `chrome.tabs.get` / `chrome.tabs.remove` calls settle.
 * - `params.tab_ids` (`number[]`): Explicit list of positive integer Chrome tab IDs to close (no wildcard closing).
 * - `params.allow_pinned` (`boolean`, default `false`): When false, pinned tabs are reported as `skipped` instead of closed.
 */
async function handleCloseTabs(params = {}) {
  const rawIds = Array.isArray(params.tab_ids) ? params.tab_ids : [];
  if (rawIds.length === 0) {
    throw new Error("Provide at least 1 integer tab_id in `tab_ids`.");
  }

  // Validate every entry strictly as a positive integer (rejecting booleans/strings/<=0) and deduplicate in order
  const seen = new Set();
  const uniqueIds = [];
  for (const raw of rawIds) {
    if (typeof raw === "boolean" || typeof raw !== "number" || !Number.isInteger(raw) || raw <= 0) {
      throw new Error(`Invalid tab_id '${String(raw)}'. Each tab_id must be a positive integer.`);
    }
    if (!seen.has(raw)) {
      seen.add(raw);
      uniqueIds.push(raw);
    }
  }

  if (uniqueIds.length > MAX_CLOSE_TABS) {
    throw new Error(`Cannot close more than ${MAX_CLOSE_TABS} tabs per call (received ${uniqueIds.length}).`);
  }

  const allowPinned = Boolean(params.allow_pinned);
  const results = [];
  let closedCount = 0;
  let skippedCount = 0;
  let notFoundCount = 0;
  let errorCount = 0;

  // Process tabs sequentially per ID so missing or protected tabs never abort valid closures in the same batch
  for (const tabId of uniqueIds) {
    let tab;
    try {
      tab = await chrome.tabs.get(tabId);
    } catch (_err) {
      notFoundCount += 1;
      results.push({
        tab_id: tabId,
        status: "not_found",
        title: "",
        url: "",
        pinned: false,
        error: "Tab not found or already closed.",
      });
      continue;
    }

    const title = (tab && tab.title) || "(Untitled Tab)";
    const url = (tab && tab.url) || "";
    const isPinned = Boolean(tab && tab.pinned);

    // Protect pinned tabs unless the caller explicitly opted in via `allow_pinned: true`
    if (isPinned && !allowPinned) {
      skippedCount += 1;
      results.push({
        tab_id: tabId,
        status: "skipped",
        title,
        url,
        pinned: true,
        reason: "Tab is pinned (pass allow_pinned=True to close pinned tabs).",
      });
      continue;
    }

    try {
      await chrome.tabs.remove(tabId);
      closedCount += 1;
      results.push({
        tab_id: tabId,
        status: "closed",
        title,
        url,
        pinned: isPinned,
      });
    } catch (err) {
      errorCount += 1;
      results.push({
        tab_id: tabId,
        status: "error",
        title,
        url,
        pinned: isPinned,
        error: err && err.message ? err.message : String(err),
      });
    }
  }

  const identity = await getOrCreateProfileIdentity();
  return {
    bridge_version: BRIDGE_VERSION,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    requested_count: uniqueIds.length,
    closed_count: closedCount,
    skipped_count: skippedCount,
    not_found_count: notFoundCount,
    error_count: errorCount,
    tabs: results.map((item) => ({
      ...item,
      profile_id: identity.profile_id,
      profile_label: identity.profile_label,
    })),
  };
}

/**
 * Validates `tab_id` and `fields` and executes `fillFormFieldsInFrame` (imported from `form_filler.js`)
 * across all frames of the target tab.
 *
 * @param {Object} params
 * @param {number} params.tab_id - Target Chrome tab ID
 * @param {Object<string, any>} params.fields - Mapping of `ref` IDs to draft values
 * @param {boolean} [params.submit_search=false] - Opt-in safe client-side `Enter` trigger for search/filter inputs only
 */
async function handleFillForm(params = {}) {
  const tabId = Number(params.tab_id);
  if (!Number.isInteger(tabId) || tabId <= 0) {
    throw new Error("`tab_id` must be a positive integer Chrome tab ID.");
  }

  const fields = params.fields;
  if (!fields || typeof fields !== "object" || Array.isArray(fields)) {
    throw new Error("`fields` must be a non-empty JSON object mapping element refs to values.");
  }
  const fieldKeys = Object.keys(fields);
  if (fieldKeys.length === 0) {
    throw new Error("`fields` cannot be empty.");
  }
  if (fieldKeys.length > MAX_FILL_FIELDS) {
    throw new Error(`Cannot fill more than ${MAX_FILL_FIELDS} fields per call (received ${fieldKeys.length}).`);
  }
  const submitSearch = Boolean(params.submit_search);

  const tab = await chrome.tabs.get(tabId);
  const url = (tab && tab.url) || "";
  if (
    !url ||
    url.startsWith("chrome://") ||
    url.startsWith("chrome-extension://") ||
    url.startsWith("edge://") ||
    url.startsWith("about:")
  ) {
    throw new Error(`Cannot fill forms on restricted browser URL: ${url || "(empty)"}`);
  }

  let injectionResults;
  try {
    injectionResults = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: fillFormFieldsInFrame,
      args: [fields, { submit_search: submitSearch }],
    });
  } catch (_allFramesErr) {
    injectionResults = await chrome.scripting.executeScript({
      target: { tabId },
      func: fillFormFieldsInFrame,
      args: [fields, { submit_search: submitSearch }],
    });
  }

  const mergedOutcomes = {};
  if (Array.isArray(injectionResults)) {
    for (const frameRes of injectionResults) {
      if (frameRes && frameRes.result && typeof frameRes.result === "object") {
        for (const [k, v] of Object.entries(frameRes.result)) {
          if (!mergedOutcomes[k]) {
            mergedOutcomes[k] = v;
          }
        }
      }
    }
  }

  const orderedResults = [];
  let filledCount = 0;
  let blockedCount = 0;
  let skippedCount = 0;
  let notFoundCount = 0;
  let searchTriggeredCount = 0;
  let searchBlockedCount = 0;

  for (const refId of fieldKeys) {
    const entry = mergedOutcomes[refId];
    if (!entry) {
      notFoundCount += 1;
      orderedResults.push({
        ref: refId,
        status: "not_found",
        reason: "Element ref not found in live DOM (page may have reloaded; re-run read_browser_tabs with include_refs=True).",
      });
    } else {
      if (entry.status === "filled") filledCount += 1;
      else if (entry.status === "blocked") blockedCount += 1;
      else if (entry.status === "skipped") skippedCount += 1;
      if (entry.search_triggered === true) searchTriggeredCount += 1;
      else if (entry.trigger_status === "blocked") searchBlockedCount += 1;
      orderedResults.push(entry);
    }
  }

  if (searchTriggeredCount > 0) {
    // Allow debounced SPA search/filter handlers a brief window to update the live DOM before caller re-reads
    await new Promise((resolve) => setTimeout(resolve, 350));
  }

  const identity = await getOrCreateProfileIdentity();
  return {
    bridge_version: BRIDGE_VERSION,
    profile_id: identity.profile_id,
    profile_label: identity.profile_label,
    tab_id: tabId,
    title: (tab && tab.title) || "",
    url,
    filled_count: filledCount,
    blocked_count: blockedCount,
    skipped_count: skippedCount,
    not_found_count: notFoundCount,
    search_triggered_count: searchTriggeredCount,
    search_blocked_count: searchBlockedCount,
    results: orderedResults,
  };
}

// ── Extension Lifecycle & Message Listeners ──────────────────────────────────

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    ensureConnections();
  });

  chrome.runtime.onStartup.addListener(() => {
    ensureConnections();
  });

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;

    if (msg.type === "NEXUS_KEEPALIVE_TICK") {
      ensureConnections();
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "NEXUS_FORCE_RECONNECT") {
      for (const key of ["api", "cli"]) {
        if (sockets[key]) {
          try {
            sockets[key].close();
          } catch (_e) {}
          sockets[key] = null;
        }
      }
      ensureConnections();
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "NEXUS_SET_PROFILE_LABEL") {
      setProfileLabel(msg.profile_label ?? msg.label ?? "")
        .then(async (identity) => {
          // Push updated profile_label immediately over any live loopback WebSockets
          await Promise.all(
            ["api", "cli"].map((key) => sendHello(sockets[key], key))
          );
          sendResponse({
            ok: true,
            profile_id: identity.profile_id,
            profile_label: identity.profile_label,
          });
        })
        .catch((err) => {
          sendResponse({
            ok: false,
            error: err && err.message ? err.message : String(err),
          });
        });
      return true; // Async response
    }

    if (msg.type === "NEXUS_GET_POPUP_STATUS") {
      Promise.all([getQuickCounts(), getOrCreateProfileIdentity()]).then(([counts, identity]) => {
        sendResponse({
          apiConnected: Boolean(sockets.api && sockets.api.readyState === WebSocket.OPEN),
          cliConnected: Boolean(sockets.cli && sockets.cli.readyState === WebSocket.OPEN),
          tabCount: counts.tabCount,
          groupCount: counts.groupCount,
          profile_id: identity.profile_id,
          profile_label: identity.profile_label,
          bridge_version: BRIDGE_VERSION,
        });
      });
      return true; // Async response
    }

    return false;
  });

  // Boot connection immediately when service worker script loads
  ensureConnections();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    BRIDGE_VERSION,
    MAX_CLOSE_TABS,
    getOrCreateProfileIdentity,
    setProfileLabel,
    handleListTabs,
    handleReadTabs,
    handleOpenTabs,
    handleCloseTabs,
    handleFillForm,
  };
}
