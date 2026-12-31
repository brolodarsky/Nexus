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
const BRIDGE_VERSION = "1.9.6";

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

// Hard bounds preventing runaway tab opening, mass tab closing, scrolling, screenshots, or massive form-fill payloads
const MAX_OPEN_TABS = 10;
const MAX_CLOSE_TABS = 20;
const MAX_FILL_FIELDS = 50;
const MAX_SCROLL_PASSES = 10;
const MAX_SCREENSHOT_TABS = 3;
const VALID_SCROLL_DIRECTIONS = new Set(["up", "down", "top", "bottom"]);
// Chrome Tab Group color enum accepted by `chrome.tabGroups.update`
const VALID_GROUP_COLORS = new Set(["grey", "blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange"]);

// Bounded SPA hydration budgets keeping batch `read_tabs` safely inside the 25s Python RPC timeout
const SPA_INITIAL_WAIT_MS = 3500;
const SPA_RETRY_WAIT_MS = 2500;
const SPA_FOCUS_HYDRATION_WAIT_MS = 5000;
const SPA_FOCUS_BATCH_BUDGET_MS = 18000;
const MIN_FOCUS_HYDRATION_WAIT_MS = 1000;
const SPA_POLL_INTERVAL_MS = 250;

// Client-rendered SPAs that often report `tab.status === "complete"` while still showing a loading shell
const HIRINGCAFE_URL_RE = /^https?:\/\/(?:[^/?#]+\.)?(?:hiringcafe\.com|hiring\.cafe)(?:[/?#]|$)/i;
const KNOWN_HYDRATION_SPA_RE =
  /(?:messages\.google\.com\/web|^https?:\/\/(?:[^/?#]+\.)?(?:hiringcafe\.com|hiring\.cafe)(?:[/?#]|$)|^https?:\/\/jobs\.ashbyhq\.com\/[^?#]+\/application(?:[/?#]|$))/i;
const BG_SPA_LOADING_PLACEHOLDER_RE =
  /\b(?:loading\s+(?:your\s+|the\s+)?(?:saved\s+)?(?:feed|jobs?|application(?:\s+form)?|page|results?|content|data|dashboard|thread|messages?|form)|fetching\s+(?:your\s+|the\s+)?(?:application(?:\s+form)?|job(?:\s+details?)?|feed|jobs?|results?|data|form)|please\s+wait\s+while|initializing\s+(?:your\s+|the\s+)?(?:app|application|feed|page|dashboard))\b/i;
const BG_SHORT_SHELL_LOADING_RE = /\b(?:loading|fetching|initializing)\s*(?:\.\.\.|…)|\bplease\s+wait\b/i;
const BG_EXACT_SHORT_LOADING_RE = /^(?:loading|fetching|please\s+wait|just\s+a\s+moment|initializing)[.!…\s]*$/i;
const BG_HIRINGCAFE_EMPTY_RE =
  /\b(?:no\s+(?:saved\s+)?jobs?|0\s+jobs?|nothing\s+saved|no\s+results?|sign\s+in|log\s+in)\b/i;
const BG_HIRINGCAFE_JOB_LINK_RE = /\/(?:viewjob|job)\/|ashbyhq|greenhouse|lever\.co/i;

// Per-window Promise chain serializing brief tab focus-and-restore so concurrent `Promise.all`
// reads in the same window never steal focus from each other or record a sibling tab as prior active.
const windowHydrationLocks = new Map();
// Per-tab Promise chain mutex serializing read/fill/close RPCs on the same `tab_id` so multi-phase
// script injections (e.g. `data-nexus-media-id` stamp -> blob capture) never interleave.
// Lock hierarchy: `tabExecutionLock -> windowFocusLock` (strictly one-way, deadlock-free).
const tabExecutionLocks = new Map();

/**
 * Serializes an async callback (`fn`) per Chrome `tabId` using a Promise-chain mutex.
 * Distinct `tabId` values execute concurrently; identical `tabId` values run strictly FIFO.
 */
async function withTabExecutionLock(tabId, fn) {
  const key = typeof tabId === "number" ? tabId : String(tabId ?? "__default__");
  const prev = tabExecutionLocks.get(key) || Promise.resolve();
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const tail = prev.then(() => gate);
  tabExecutionLocks.set(key, tail);
  await prev;
  try {
    return await fn();
  } finally {
    release();
    if (tabExecutionLocks.get(key) === tail) {
      tabExecutionLocks.delete(key);
    }
  }
}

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
      } else if (action === "reload_extension") {
        // Schedule `chrome.runtime.reload()` slightly after sending the RPC ack so callers receive a clean response
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: true,
          data: {
            bridge_version: BRIDGE_VERSION,
            reloading: true,
          },
        });
        if (typeof chrome !== "undefined" && chrome.runtime && typeof chrome.runtime.reload === "function") {
          setTimeout(() => {
            try {
              chrome.runtime.reload();
            } catch (_reloadErr) {}
          }, 60);
        }
      } else {
        safeSend(ws, {
          type: "response",
          request_id: requestId,
          ok: false,
          error: `Unsupported action: '${action}'. Allowed actions: ping, list_tabs, read_tabs, open_tabs, close_tabs, fill_form, reload_extension.`,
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
  const allowSave = Boolean(params.allow_save);
  const allowRemoveItem = Boolean(params.allow_remove_item);
  const focusTab = Boolean(params.focus_tab);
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
  const captureScreenshot = Boolean(params.capture_screenshot);
  const annotateRefs = params.annotate_refs !== false;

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

  // Batch wall-clock ceiling for brief focus-and-restore hydration across concurrent `Promise.all` reads
  const batchFocusDeadline = Date.now() + SPA_FOCUS_BATCH_BUDGET_MS;

  // Helper extracting all frames (with top-frame fallback) so initial reads and post-hydration retries stay identical
  const extractTabFrames = async (tabId) => {
    try {
      // Inject across all frames to capture embedded application forms (Greenhouse/Lever/Typeform/Luma)
      return await chrome.scripting.executeScript({
        target: { tabId, allFrames: true },
        func: extractTabMarkdownReadOnly,
        args: [maxChars, includeRefs, selector, textFilter, allowSave, allowRemoveItem],
      });
    } catch (_allFramesErr) {
      // Fall back to top frame if an iframe policy rejects allFrames injection
      return await chrome.scripting.executeScript({
        target: { tabId },
        func: extractTabMarkdownReadOnly,
        args: [maxChars, includeRefs, selector, textFilter, allowSave, allowRemoveItem],
      });
    }
  };

  // Helper resolving primary frame metadata from an `executeScript` result array
  const pickPrimaryFrame = (injectionResults) => {
    const validFrames = Array.isArray(injectionResults)
      ? injectionResults.filter((r) => r && r.result)
      : [];
    if (validFrames.length === 0) {
      return { validFrames, primaryFrame: null, first: null };
    }
    const primaryFrame =
      validFrames.find((r) => r.frameId === 0) ||
      validFrames.find((r) => !r.result.is_subframe) ||
      validFrames[0];
    return { validFrames, primaryFrame, first: primaryFrame.result };
  };

  // Extract content from each target tab in parallel (serialized per `tab_id` so concurrent RPCs
  // on the same tab never interleave multi-phase DOM/media/ref injections).
  const results = await Promise.all(
    targetTabs.map((tab, idx) =>
      withTabExecutionLock(tab.tab_id, async () => {
        let currentTab = tab;
      let url = currentTab.url || "";
      let initialSpaWaitRan = false;
      let initialSpaWaitResult = null;
      let hydrationOutcome = null;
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
          initialSpaWaitRan = true;
          initialSpaWaitResult = await waitForTabAndSpaReadyDetailed(currentTab.tab_id, 5000);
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
        } else if (currentTab.status === "loading" || KNOWN_HYDRATION_SPA_RE.test(url)) {
          // Wait briefly for loading tabs or client-rendered SPAs (Google Messages, HiringCafe, Ashby `/application`)
          initialSpaWaitRan = true;
          initialSpaWaitResult = await waitForTabAndSpaReadyDetailed(currentTab.tab_id, SPA_INITIAL_WAIT_MS);
        }

        // Run hover/click/scroll phases inside `extractTabWithBriefFocus` when targeting an unfocused,
        // unpinned tab so Chromium unthrottles layout, focus, and `requestAnimationFrame` during
        // pointer clicks and async GraphQL settles (e.g. Instagram inline voice transcriptions), then
        // unconditionally restore the window's prior active tab in `finally`.
        let hoverOutcome = null;
        let clickOutcome = null;
        let scrollOutcome = null;
        const runInteractivePhasesAndExtract = async () => {
          // Optional Phase B1: Guarded hover action to reveal JS-driven flyout submenus or collapsed-rail tooltips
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
          if (clickRef) {
            let beforeTabIds = new Set();
            if (chrome.tabs && typeof chrome.tabs.query === "function") {
              try {
                const allBefore = await chrome.tabs.query({});
                if (Array.isArray(allBefore)) {
                  beforeTabIds = new Set(allBefore.map((t) => t && t.id).filter((id) => typeof id === "number"));
                }
              } catch (_btErr) {}
            }

            let popupTrackerInstalled = false;
            if (typeof installClickPopupTrackerInMainWorld === "function") {
              try {
                await chrome.scripting.executeScript({
                  target: { tabId: currentTab.tab_id },
                  world: "MAIN",
                  func: installClickPopupTrackerInMainWorld,
                });
                popupTrackerInstalled = true;
              } catch (_ptErr) {}
            }

            let capturedPopups = [];
            const urlBeforeClick = currentTab.url || "";
            try {
              let clickInjections = [];
              try {
                clickInjections = await chrome.scripting.executeScript({
                  target: { tabId: currentTab.tab_id, allFrames: true },
                  func: clickElementByRefInFrame,
                  args: [clickRef, allowSave, allowRemoveItem],
                });
              } catch (_e) {
                clickInjections = await chrome.scripting.executeScript({
                  target: { tabId: currentTab.tab_id },
                  func: clickElementByRefInFrame,
                  args: [clickRef, allowSave, allowRemoveItem],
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
                const isAsyncInlineDisclosure = /\b(?:transcription|transcript|translate|translation)\b/i.test(
                  String(clickOutcome.label || "")
                );
                await new Promise((resolve) => setTimeout(resolve, isAsyncInlineDisclosure ? 1100 : 600));
                await waitForTabAndSpaReady(currentTab.tab_id, isAsyncInlineDisclosure ? 3500 : 2500);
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
            } finally {
              // Unconditionally restore `window.open` in the tab's MAIN world even if click/settle threw
              if (popupTrackerInstalled && typeof drainClickPopupTrackerInMainWorld === "function") {
                try {
                  const drained = await chrome.scripting.executeScript({
                    target: { tabId: currentTab.tab_id },
                    world: "MAIN",
                    func: drainClickPopupTrackerInMainWorld,
                  });
                  const drainRes = Array.isArray(drained) && drained[0] && drained[0].result ? drained[0].result : null;
                  if (drainRes && Array.isArray(drainRes.popups)) {
                    capturedPopups = drainRes.popups;
                  }
                } catch (_drErr) {}
              }
            }

            if (clickOutcome && clickOutcome.status === "clicked") {
              let openedTab = null;
              if (chrome.tabs && typeof chrome.tabs.query === "function") {
                try {
                  const allAfter = await chrome.tabs.query({});
                  if (Array.isArray(allAfter)) {
                    const newTabs = allAfter.filter((t) => t && typeof t.id === "number" && !beforeTabIds.has(t.id));
                    openedTab = newTabs.find((t) => t.openerTabId === currentTab.tab_id) || null;
                    if (!openedTab && targetTabs.length === 1) {
                      openedTab =
                        newTabs.find(
                          (t) =>
                            t.windowId === currentTab.window_id &&
                            /^https?:\/\//i.test(String(t.pendingUrl || t.url || ""))
                        ) || null;
                    }
                  }
                } catch (_atErr) {}
              }

              if (openedTab) {
                clickOutcome.opened_tab_id = openedTab.id;
                clickOutcome.opened_url = openedTab.pendingUrl || openedTab.url || "";
              } else {
                const firstPopupUrl = capturedPopups.find((p) => p && /^https?:\/\//i.test(String(p.url || "")));
                const fallbackBlank =
                  clickOutcome.target_blank_href &&
                  /^https?:\/\//i.test(clickOutcome.target_blank_href) &&
                  clickOutcome.target_blank_href !== currentTab.url &&
                  currentTab.url === urlBeforeClick
                    ? clickOutcome.target_blank_href
                    : "";
                const blockedUrl = (firstPopupUrl && firstPopupUrl.url) || fallbackBlank;
                if (blockedUrl) {
                  clickOutcome.popup_blocked_url = blockedUrl;
                }
              }
            }
          }

          // Optional Phase C: Scroll active container (`up`, `down`, `top`, `bottom`) before DOM extraction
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

          return await extractTabFrames(currentTab.tab_id);
        };

        let injectionResults;
        const needsBriefFocus =
          !currentTab.active &&
          !currentTab.pinned &&
          (focusTab || Boolean(clickRef) || Boolean(hoverRef) || (navigateUrl && includeRefs));
        if (needsBriefFocus) {
          const effectiveDeadline =
            clickRef || hoverRef ? Math.max(batchFocusDeadline, Date.now() + 6000) : batchFocusDeadline;
          const preFocusSettleMs = clickRef || hoverRef ? 100 : 320;
          const focusExtract = await extractTabWithBriefFocus(
            currentTab.tab_id,
            currentTab.window_id,
            effectiveDeadline,
            runInteractivePhasesAndExtract,
            preFocusSettleMs
          );
          injectionResults = focusExtract.injectionResults;
        } else {
          injectionResults = await runInteractivePhasesAndExtract();
        }
        let { validFrames, primaryFrame, first } = pickPrimaryFrame(injectionResults);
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

        // Bounded SPA hydration recovery: if extraction returned a short loading shell (e.g.
        // HiringCafe "Loading your feed..." or Ashby "Fetching application form"), run a settle
        // wait (when not already stalled) and, for unfocused unpinned tabs, brief focus-and-restore.
        const initialReadyFlag = initialSpaWaitResult ? Boolean(initialSpaWaitResult.ready) : null;
        const initialSpaReason = initialSpaWaitResult ? initialSpaWaitResult.reason : null;
        if (isLikelyLoadingShellResult(first, first.url || url, { initialSpaReady: initialReadyFlag, initialSpaReason })) {
          let retried = false;
          let settleResult = initialSpaWaitResult;
          if (!initialSpaWaitRan || initialReadyFlag === true) {
            retried = true;
            settleResult = await waitForTabAndSpaReadyDetailed(currentTab.tab_id, SPA_RETRY_WAIT_MS);
          }

          let focusResult = null;
          if (!settleResult || !settleResult.ready) {
            retried = true;
            focusResult = await hydrateTabWithBriefFocus(
              currentTab.tab_id,
              currentTab.window_id,
              batchFocusDeadline,
              SPA_FOCUS_HYDRATION_WAIT_MS
            );
          }

          if (retried) {
            const retryInjection = await extractTabFrames(currentTab.tab_id);
            const retryPicked = pickPrimaryFrame(retryInjection);
            if (retryPicked.validFrames.length > 0 && retryPicked.first && !retryPicked.first.selector_error) {
              validFrames = retryPicked.validFrames;
              primaryFrame = retryPicked.primaryFrame;
              first = retryPicked.first;
            }
          }

          const finalHydrated = focusResult
            ? Boolean(focusResult.hydrated)
            : Boolean(settleResult && settleResult.ready);
          hydrationOutcome = {
            waited: Boolean(initialSpaWaitRan || retried),
            initial_ready: initialReadyFlag,
            initial_reason: initialSpaWaitResult ? initialSpaWaitResult.reason : "loading_shell_detected",
            retried,
            focus_attempted: Boolean(focusResult && focusResult.attempted),
            focus_restored: Boolean(focusResult && focusResult.restored),
            focus_skipped_reason: focusResult ? focusResult.skipped_reason : null,
            hydrated: finalHydrated,
            final_reason: focusResult ? focusResult.reason : (settleResult ? settleResult.reason : null),
          };
        } else if (initialSpaWaitRan && initialSpaWaitResult) {
          hydrationOutcome = {
            waited: true,
            initial_ready: Boolean(initialSpaWaitResult.ready),
            initial_reason: initialSpaWaitResult.reason,
            retried: false,
            focus_attempted: false,
            focus_restored: false,
            focus_skipped_reason: null,
            hydrated: Boolean(initialSpaWaitResult.ready),
            final_reason: initialSpaWaitResult.reason,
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

        // Optional Phase E: Capture viewport JPEG screenshot with Set-of-Mark `[ref]` overlay badges & 2D layout map
        let screenshotBase64 = null;
        let screenshotMime = null;
        let screenshotError = null;
        let layoutInfo = null;
        if (captureScreenshot) {
          if (idx >= MAX_SCREENSHOT_TABS) {
            screenshotError = `Batch screenshot cap (${MAX_SCREENSHOT_TABS} tabs) exceeded; target fewer tabs.`;
          } else {
            const shotRes = await captureTabScreenshotWithSoM(currentTab.tab_id, currentTab.window_id, {
              annotate: annotateRefs && includeRefs,
              maxBadges: 90,
            });
            layoutInfo = shotRes.layout_info || null;
            if (shotRes.ok && shotRes.screenshot_base64) {
              screenshotBase64 = shotRes.screenshot_base64;
              screenshotMime = shotRes.screenshot_mime || "image/jpeg";
            } else if (shotRes.screenshot_error) {
              screenshotError = shotRes.screenshot_error;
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
          hydration_outcome: hydrationOutcome,
          layout_info: layoutInfo,
          screenshot_base64: screenshotBase64,
          screenshot_mime: screenshotMime,
          screenshot_error: screenshotError,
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
    )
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
 * Detects whether an initial `extractTabMarkdownReadOnly` result still reflects a short
 * client-side SPA loading shell (e.g., HiringCafe "Loading your feed..." or Ashby
 * "Fetching application form") rather than hydrated content or a filtered selector miss.
 */
function isLikelyLoadingShellResult(frameResult, url, options = {}) {
  if (!frameResult || frameResult.selector_error || frameResult.selector_matched === 0) {
    return false;
  }
  const safeUrlEarly = typeof url === "string" ? url : "";
  // Retry even on long SSR HiringCafe pages when header search controls have not hydrated yet
  if (
    HIRINGCAFE_URL_RE.test(safeUrlEarly) &&
    options.initialSpaReady === false &&
    options.initialSpaReason === "hiringcafe_hydrating_controls"
  ) {
    return true;
  }
  const unfilteredLen = Number(frameResult.unfiltered_char_count || 0);
  if (unfilteredLen >= 1500) {
    return false;
  }

  const rawMd = typeof frameResult.markdown === "string" ? frameResult.markdown : "";
  const flatText = rawMd.replace(/\s+/g, " ").trim();
  const effectiveLen =
    unfilteredLen > 0 ? unfilteredLen : Math.max(Number(frameResult.char_count || 0), flatText.length);
  const safeUrl = typeof url === "string" ? url : "";
  const isHiringCafe = HIRINGCAFE_URL_RE.test(safeUrl);
  const isKnownSpa = KNOWN_HYDRATION_SPA_RE.test(safeUrl);

  if (effectiveLen < (isKnownSpa ? 1500 : 600) && BG_SPA_LOADING_PLACEHOLDER_RE.test(flatText)) {
    return true;
  }
  if (effectiveLen < 200 && (BG_SHORT_SHELL_LOADING_RE.test(flatText) || BG_EXACT_SHORT_LOADING_RE.test(flatText))) {
    return true;
  }
  // HiringCafe may stall on a sparse nav-only shell without emitting literal "Loading your feed"
  if (
    isHiringCafe &&
    options.initialSpaReady === false &&
    effectiveLen < 450 &&
    !BG_HIRINGCAFE_EMPTY_RE.test(flatText) &&
    !BG_HIRINGCAFE_JOB_LINK_RE.test(rawMd)
  ) {
    return true;
  }
  return false;
}

/**
 * Serializes an async callback (`fn`) per Chrome `windowId` using a Promise chain mutex so
 * parallel `read_tabs` calls never steal focus from each other or capture a sibling tab as prior active.
 */
async function withWindowFocusLock(windowId, fn) {
  const key = typeof windowId === "number" ? windowId : "__default__";
  const prev = windowHydrationLocks.get(key) || Promise.resolve();
  let release;
  // Hold the next waiter on `gate` until the current tab finishes hydrating and restores focus
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const tail = prev.then(() => gate);
  windowHydrationLocks.set(key, tail);
  await prev;
  try {
    return await fn();
  } finally {
    release();
    if (windowHydrationLocks.get(key) === tail) {
      windowHydrationLocks.delete(key);
    }
  }
}

/**
 * Performs a single `chrome.tabs.get` + `checkSpaDomReadyInFrame` probe without sleeping.
 * Treats script-injection failures as non-blocking (`ready: true`) so restricted tabs do not spin.
 */
async function probeSpaDomReady(tabId) {
  try {
    const tabInfo = await chrome.tabs.get(tabId);
    if (!tabInfo) {
      return { ready: false, reason: "tab_missing", tabMissing: true, tabInfo: null };
    }
    if (tabInfo.status !== "complete") {
      return { ready: false, reason: "document_loading", tabMissing: false, tabInfo };
    }
    try {
      const probe = await chrome.scripting.executeScript({
        target: { tabId },
        func: checkSpaDomReadyInFrame,
      });
      const res = Array.isArray(probe) && probe[0] ? probe[0].result : null;
      if (res && typeof res === "object") {
        return {
          ready: Boolean(res.ready),
          reason: res.reason || (res.ready ? "dom_ready" : "spa_hydrating"),
          tabMissing: false,
          tabInfo,
        };
      }
      return { ready: false, reason: "probe_empty", tabMissing: false, tabInfo };
    } catch (_probeErr) {
      return { ready: true, reason: "probe_unavailable", tabMissing: false, tabInfo };
    }
  } catch (_tabErr) {
    return { ready: false, reason: "tab_missing", tabMissing: true, tabInfo: null };
  }
}

/**
 * Polls `probeSpaDomReady` until an opened/navigated SPA settles or `maxWaitMs` elapses.
 * Returns `{ ready, reason, tabMissing }` so callers know whether hydration finished or stalled.
 */
async function waitForTabAndSpaReadyDetailed(tabId, maxWaitMs = 4000, pollIntervalMs = SPA_POLL_INTERVAL_MS) {
  const deadline = Date.now() + Math.max(500, Number(maxWaitMs) || 4000);
  const pollMs = Math.max(20, Number(pollIntervalMs) || SPA_POLL_INTERVAL_MS);
  let lastState = { ready: false, reason: "timeout", tabMissing: false };
  while (Date.now() < deadline) {
    const state = await probeSpaDomReady(tabId);
    if (state.tabMissing) {
      return { ready: false, reason: "tab_missing", tabMissing: true };
    }
    if (state.ready) {
      return { ready: true, reason: state.reason, tabMissing: false };
    }
    lastState = { ready: false, reason: state.reason, tabMissing: false };
    await new Promise((resolve) => setTimeout(resolve, pollMs));
  }
  return lastState;
}

/**
 * Polls `chrome.tabs.get` and `checkSpaDomReadyInFrame` (imported from `tab_actions.js`)
 * until an opened/navigated SPA settles or `maxWaitMs` elapses.
 */
async function waitForTabAndSpaReady(tabId, maxWaitMs = 4000) {
  const detailed = await waitForTabAndSpaReadyDetailed(tabId, maxWaitMs);
  return detailed.ready;
}

/**
 * Briefly activates an unfocused, unpinned background tab inside its existing window so Chromium
 * paints CSS modal fade-in transitions (`opacity: 0 -> 1`), runs `extractFn()` while active, and
 * ALWAYS restores the window's prior active tab in `finally` — never calling `chrome.windows.update`.
 */
async function extractTabWithBriefFocus(tabId, windowId, batchFocusDeadline, extractFn, settleMs = 320) {
  if (!chrome.tabs || typeof chrome.tabs.update !== "function") {
    return { injectionResults: await extractFn(), focusApplied: false, focusRestored: false };
  }
  if (typeof batchFocusDeadline === "number" && Date.now() + 120 > batchFocusDeadline) {
    return { injectionResults: await extractFn(), focusApplied: false, focusRestored: false };
  }

  return withWindowFocusLock(windowId, async () => {
    let liveTab;
    try {
      liveTab = await chrome.tabs.get(tabId);
    } catch (_e) {
      return { injectionResults: await extractFn(), focusApplied: false, focusRestored: false };
    }
    if (!liveTab || liveTab.pinned || liveTab.active) {
      return { injectionResults: await extractFn(), focusApplied: false, focusRestored: false };
    }

    let priorActiveTabId = null;
    const targetWinId = typeof liveTab.windowId === "number" ? liveTab.windowId : windowId;
    try {
      const queryOpts =
        typeof targetWinId === "number" ? { windowId: targetWinId, active: true } : { active: true };
      const activeTabs = await chrome.tabs.query(queryOpts);
      if (
        Array.isArray(activeTabs) &&
        activeTabs[0] &&
        typeof activeTabs[0].id === "number" &&
        activeTabs[0].id !== tabId
      ) {
        priorActiveTabId = activeTabs[0].id;
      }
    } catch (_queryErr) {}

    let focusApplied = false;
    let focusRestored = false;
    let injectionResults = [];
    try {
      await chrome.tabs.update(tabId, { active: true });
      focusApplied = true;
      if (settleMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, settleMs));
      }
      injectionResults = await extractFn();
    } finally {
      if (focusApplied && priorActiveTabId !== null) {
        try {
          const priorStillOpen = await chrome.tabs.get(priorActiveTabId);
          if (priorStillOpen) {
            await chrome.tabs.update(priorActiveTabId, { active: true });
            focusRestored = true;
          }
        } catch (_restoreErr) {
          focusRestored = false;
        }
      }
    }
    return { injectionResults, focusApplied, focusRestored };
  });
}

/**
 * Briefly activates a throttled, unfocused, unpinned background SPA tab inside its existing window
 * so Chrome unthrottles client-side hydration (e.g., HiringCafe React/Next.js feeds), then ALWAYS
 * restores the window's prior active tab in `finally` — never navigating, mutating, or submitting.
 */
async function hydrateTabWithBriefFocus(
  tabId,
  windowId,
  batchFocusDeadline,
  maxWaitMs = SPA_FOCUS_HYDRATION_WAIT_MS
) {
  if (!chrome.tabs || typeof chrome.tabs.update !== "function") {
    return {
      attempted: false,
      restored: false,
      hydrated: false,
      skipped_reason: "tabs_update_unavailable",
      reason: "tabs_update_unavailable",
    };
  }
  if (Date.now() + MIN_FOCUS_HYDRATION_WAIT_MS > batchFocusDeadline) {
    return {
      attempted: false,
      restored: false,
      hydrated: false,
      skipped_reason: "batch_budget_exhausted",
      reason: "batch_budget_exhausted",
    };
  }

  return withWindowFocusLock(windowId, async () => {
    const remainingBudget = batchFocusDeadline - Date.now();
    if (remainingBudget < MIN_FOCUS_HYDRATION_WAIT_MS) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "batch_budget_exhausted",
        reason: "batch_budget_exhausted",
      };
    }

    // Re-read fresh tab state inside the lock so pinned or already-active tabs are never disrupted
    let liveTab;
    try {
      liveTab = await chrome.tabs.get(tabId);
    } catch (_e) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "tab_unavailable",
        reason: "tab_unavailable",
      };
    }
    if (!liveTab) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "tab_unavailable",
        reason: "tab_unavailable",
      };
    }
    if (liveTab.pinned) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "pinned_tab",
        reason: "pinned_tab",
      };
    }
    if (liveTab.active) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "already_active",
        reason: "already_active",
      };
    }

    // Re-probe before changing focus in case the tab finished hydrating while waiting for the lock
    const preProbe = await probeSpaDomReady(tabId);
    if (preProbe.tabMissing) {
      return {
        attempted: false,
        restored: false,
        hydrated: false,
        skipped_reason: "tab_unavailable",
        reason: "tab_unavailable",
      };
    }
    if (preProbe.ready) {
      return {
        attempted: false,
        restored: false,
        hydrated: true,
        skipped_reason: "already_hydrated_on_lock",
        reason: preProbe.reason,
      };
    }

    // Capture the active tab within the same window only (never calls `chrome.windows.update`)
    let priorActiveTabId = null;
    const targetWinId = typeof liveTab.windowId === "number" ? liveTab.windowId : windowId;
    try {
      const queryOpts =
        typeof targetWinId === "number" ? { windowId: targetWinId, active: true } : { active: true };
      const activeTabs = await chrome.tabs.query(queryOpts);
      if (
        Array.isArray(activeTabs) &&
        activeTabs[0] &&
        typeof activeTabs[0].id === "number" &&
        activeTabs[0].id !== tabId
      ) {
        priorActiveTabId = activeTabs[0].id;
      }
    } catch (_queryErr) {}

    let focusApplied = false;
    let restored = false;
    let waitRes = { ready: false, reason: "focus_not_applied", tabMissing: false };
    const effectiveWaitMs = Math.min(maxWaitMs, remainingBudget);

    try {
      await chrome.tabs.update(tabId, { active: true });
      focusApplied = true;
      waitRes = await waitForTabAndSpaReadyDetailed(tabId, effectiveWaitMs);
    } catch (_focusErr) {
      waitRes = { ready: false, reason: "focus_update_failed", tabMissing: false };
    } finally {
      // Restore focus unconditionally in `finally` even if hydration timed out or threw
      if (focusApplied && priorActiveTabId !== null) {
        try {
          const priorStillOpen = await chrome.tabs.get(priorActiveTabId);
          if (priorStillOpen) {
            await chrome.tabs.update(priorActiveTabId, { active: true });
            restored = true;
          }
        } catch (_restoreErr) {
          // Prior tab closed during hydration; fail softly without breaking the extraction
          restored = false;
        }
      }
    }

    return {
      attempted: focusApplied,
      restored,
      hydrated: Boolean(waitRes.ready),
      skipped_reason: null,
      reason: waitRes.reason,
      prior_active_tab_id: priorActiveTabId,
    };
  });
}

/**
 * Captures a JPEG viewport screenshot of `tabId` with optional Set-of-Mark `[ref]` overlay badges
 * and 2D spatial layout telemetry. Serialized per Chrome window via `withWindowFocusLock`, never
 * calls `chrome.windows.update`, and unconditionally removes overlay badges + restores the window's
 * prior active tab inside `finally` even if `captureVisibleTab` throws.
 */
async function captureTabScreenshotWithSoM(tabId, windowId, options = {}) {
  // Bounds extension/compositor calls so occluded or minimized OS windows fail fast
  // while preserving DOM Markdown and 2D layout telemetry instead of hanging the RPC.
  const withBoundedTimeout = (promise, ms, label) =>
    new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`${label}_timeout_${ms}ms`)), ms);
      Promise.resolve(promise).then(
        (val) => {
          clearTimeout(timer);
          resolve(val);
        },
        (err) => {
          clearTimeout(timer);
          reject(err);
        }
      );
    });

  return withWindowFocusLock(windowId, async () => {
    let liveTab;
    try {
      liveTab = await chrome.tabs.get(tabId);
    } catch (_e) {
      return { ok: false, screenshot_base64: null, screenshot_mime: "image/jpeg", screenshot_error: "tab_unavailable", layout_info: null, focus_restored: false };
    }
    if (!liveTab) {
      return { ok: false, screenshot_base64: null, screenshot_mime: "image/jpeg", screenshot_error: "tab_unavailable", layout_info: null, focus_restored: false };
    }

    const targetWinId = typeof liveTab.windowId === "number" ? liveTab.windowId : windowId;
    let priorActiveTabId = null;
    if (!liveTab.active && chrome.tabs && typeof chrome.tabs.query === "function") {
      try {
        const queryOpts = typeof targetWinId === "number" ? { windowId: targetWinId, active: true } : { active: true };
        const activeTabs = await chrome.tabs.query(queryOpts);
        if (Array.isArray(activeTabs) && activeTabs[0] && typeof activeTabs[0].id === "number" && activeTabs[0].id !== tabId) {
          priorActiveTabId = activeTabs[0].id;
        }
      } catch (_qErr) {}
    }

    let focusApplied = false;
    let restored = false;
    let layoutInfo = null;
    let screenshotBase64 = null;
    let errMsg = null;

    try {
      if (!liveTab.active && chrome.tabs && typeof chrome.tabs.update === "function") {
        await chrome.tabs.update(tabId, { active: true });
        focusApplied = true;
        // Brief settle delay lets Chromium paint the newly activated tab before grabbing its frame buffer
        await new Promise((resolve) => setTimeout(resolve, 80));
      }

      if (chrome.scripting && typeof chrome.scripting.executeScript === "function") {
        try {
          const overlayRes = await withBoundedTimeout(
            chrome.scripting.executeScript({
              target: { tabId },
              func: renderSetOfMarkOverlayInFrame,
              args: [{ annotate: options.annotate !== false, maxBadges: Number(options.maxBadges) || 90 }],
            }),
            4000,
            "overlay"
          );
          if (Array.isArray(overlayRes) && overlayRes[0] && overlayRes[0].result) {
            layoutInfo = overlayRes[0].result;
          }
        } catch (ovErr) {
          errMsg = `overlay_error: ${ovErr && ovErr.message ? ovErr.message : String(ovErr)}`;
        }
      }

      if (!chrome.tabs || typeof chrome.tabs.captureVisibleTab !== "function") {
        errMsg = errMsg || "captureVisibleTab_unavailable";
      } else {
        const dataUrl = await withBoundedTimeout(
          chrome.tabs.captureVisibleTab(targetWinId, { format: "jpeg", quality: 72 }),
          5000,
          "captureVisibleTab"
        );
        if (typeof dataUrl === "string" && dataUrl.length > 0) {
          screenshotBase64 = dataUrl.replace(/^data:image\/[a-z0-9.+-]+;base64,/i, "");
        } else {
          errMsg = errMsg || "captureVisibleTab_empty";
        }
      }
    } catch (capErr) {
      errMsg = capErr && capErr.message ? capErr.message : String(capErr);
    } finally {
      // Unconditionally remove injected SoM badges before releasing focus so the user never sees stuck overlays
      if (chrome.scripting && typeof chrome.scripting.executeScript === "function") {
        try {
          await withBoundedTimeout(
            chrome.scripting.executeScript({
              target: { tabId },
              func: removeSetOfMarkOverlayInFrame,
            }),
            2000,
            "overlay_cleanup"
          );
        } catch (_rmErr) {}
      }
      if (focusApplied && priorActiveTabId !== null && chrome.tabs && typeof chrome.tabs.update === "function") {
        try {
          const priorStillOpen = await chrome.tabs.get(priorActiveTabId);
          if (priorStillOpen) {
            await chrome.tabs.update(priorActiveTabId, { active: true });
            restored = true;
          }
        } catch (_restErr) {
          restored = false;
        }
      }
    }

    return {
      ok: Boolean(screenshotBase64),
      screenshot_base64: screenshotBase64,
      screenshot_mime: "image/jpeg",
      screenshot_error: screenshotBase64 ? null : errMsg,
      layout_info: layoutInfo,
      focus_restored: restored,
    };
  });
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

  // Process tabs sequentially per ID so missing or protected tabs never abort valid closures in the same batch;
  // acquire per-tab mutex so close never races an in-flight read or form fill on the same tab.
  for (const tabId of uniqueIds) {
    await withTabExecutionLock(tabId, async () => {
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
        return;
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
        return;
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
    });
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
 * @param {Object<string, any>} [params.fields={}] - Mapping of `ref` IDs to draft values
 * @param {Object<string, {filename: string, mime_type: string, data_base64: string, size_bytes: number}>} [params.files] - Allowlisted local file payloads attached via `DataTransfer`
 * @param {boolean} [params.submit_search=false] - Opt-in safe client-side `Enter` trigger for search/filter inputs only
 */
async function handleFillForm(params = {}) {
  const tabId = Number(params.tab_id);
  if (!Number.isInteger(tabId) || tabId <= 0) {
    throw new Error("`tab_id` must be a positive integer Chrome tab ID.");
  }

  const rawFields = params.fields;
  const fields =
    rawFields && typeof rawFields === "object" && !Array.isArray(rawFields) ? rawFields : {};
  if (rawFields !== undefined && rawFields !== null && (typeof rawFields !== "object" || Array.isArray(rawFields))) {
    throw new Error("`fields` must be a JSON object mapping element refs to values.");
  }
  const rawFiles = params.files;
  const filesMap =
    rawFiles && typeof rawFiles === "object" && !Array.isArray(rawFiles) ? rawFiles : {};
  if (rawFiles !== undefined && rawFiles !== null && (typeof rawFiles !== "object" || Array.isArray(rawFiles))) {
    throw new Error("`files` must be a JSON object mapping element refs to encoded file payloads.");
  }

  const fieldKeys = Object.keys(fields);
  const fileKeys = Object.keys(filesMap);
  const allKeys = [...fieldKeys, ...fileKeys.filter((k) => !Object.prototype.hasOwnProperty.call(fields, k))];
  if (allKeys.length === 0) {
    throw new Error("Provide at least one entry in `fields` or `files`.");
  }
  if (allKeys.length > MAX_FILL_FIELDS) {
    throw new Error(`Cannot fill more than ${MAX_FILL_FIELDS} fields/files per call (received ${allKeys.length}).`);
  }
  const submitSearch = Boolean(params.submit_search);

  return withTabExecutionLock(tabId, async () => {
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

  const fillOptions = {
    submit_search: submitSearch,
    defer_search_enter: submitSearch,
    ...(typeof params.blur_after_fill === "boolean" ? { blur_after_fill: params.blur_after_fill } : {}),
    ...(fileKeys.length > 0 ? { files: filesMap } : {}),
  };

  let injectionResults;
  try {
    injectionResults = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: fillFormFieldsInFrame,
      args: [fields, fillOptions],
    });
  } catch (_allFramesErr) {
    injectionResults = await chrome.scripting.executeScript({
      target: { tabId },
      func: fillFormFieldsInFrame,
      args: [fields, fillOptions],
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

  // Mirror React `_valueTracker` reset and `input`/`change` (+ optional `blur`/`focusout`) in the page's MAIN world
  // so controlled React inline auto-save editors (e.g. Handshake Projects) detect the value delta.
  const mainWorldEntries = [];
  for (const refId of fieldKeys) {
    const entry = mergedOutcomes[refId];
    if (entry && entry.status === "filled" && (entry.tag === "INPUT" || entry.tag === "TEXTAREA")) {
      mainWorldEntries.push({
        ref: refId,
        prev_value: String(entry.prev_value ?? ""),
        new_value: String(entry.new_value ?? ""),
        should_blur: Boolean(entry.blurred),
      });
    }
  }
  if (mainWorldEntries.length > 0 && typeof syncFilledTextControlsInMainWorld === "function") {
    try {
      await chrome.scripting.executeScript({
        target: { tabId, allFrames: true },
        world: "MAIN",
        func: syncFilledTextControlsInMainWorld,
        args: [mainWorldEntries],
      });
    } catch (_mwAllErr) {
      try {
        await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          func: syncFilledTextControlsInMainWorld,
          args: [mainWorldEntries],
        });
      } catch (_mwTopErr) {}
    }
  }

  for (const refId of allKeys) {
    const entry = mergedOutcomes[refId];
    if (entry && Object.prototype.hasOwnProperty.call(entry, "prev_value")) {
      delete entry.prev_value;
    }
  }

  // Phase 2: Wait 65ms so React 18 / Vue / Next.js controlled inputs commit `.value` before Enter fires
  const deferredRefs = fieldKeys.filter((k) => mergedOutcomes[k] && mergedOutcomes[k].search_deferred === true);
  if (deferredRefs.length > 0 && typeof triggerDeferredSearchEnterInFrame === "function") {
    await new Promise((resolve) => setTimeout(resolve, 65));
    let trigInjections = [];
    try {
      trigInjections = await chrome.scripting.executeScript({
        target: { tabId, allFrames: true },
        func: triggerDeferredSearchEnterInFrame,
        args: [deferredRefs],
      });
    } catch (_trigAllErr) {
      try {
        trigInjections = await chrome.scripting.executeScript({
          target: { tabId },
          func: triggerDeferredSearchEnterInFrame,
          args: [deferredRefs],
        });
      } catch (_trigTopErr) {}
    }
    const mergedTriggers = {};
    if (Array.isArray(trigInjections)) {
      for (const fr of trigInjections) {
        if (fr && fr.result && typeof fr.result === "object") {
          for (const [k, v] of Object.entries(fr.result)) {
            if (!mergedTriggers[k]) mergedTriggers[k] = v;
          }
        }
      }
    }
    for (const refId of deferredRefs) {
      const entry = mergedOutcomes[refId];
      if (!entry) continue;
      delete entry.search_deferred;
      const trig = mergedTriggers[refId];
      if (trig && trig.triggered) {
        entry.search_triggered = true;
        entry.trigger_method = trig.trigger_method || "deferred_enter_event";
        entry.autocomplete_open = Boolean(trig.autocomplete_open);
      } else {
        entry.search_triggered = false;
        entry.trigger_status = "skipped";
        entry.trigger_reason = (trig && trig.reason) || "Deferred Enter trigger did not run.";
      }
    }
  }

  const orderedResults = [];
  let filledCount = 0;
  let blockedCount = 0;
  let staleCount = 0;
  let skippedCount = 0;
  let notFoundCount = 0;
  let searchTriggeredCount = 0;
  let searchBlockedCount = 0;

  for (const refId of allKeys) {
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
      else if (entry.status === "stale_ref") staleCount += 1;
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
    stale_count: staleCount,
    skipped_count: skippedCount,
    not_found_count: notFoundCount,
    search_triggered_count: searchTriggeredCount,
    search_blocked_count: searchBlockedCount,
    results: orderedResults,
  };
  });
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
    captureTabScreenshotWithSoM,
    withTabExecutionLock,
  };
}
