"use client";

/**
 * page.tsx (`/chat`) — Route orchestrator for the Nexus Chat workspace.
 * Coordinates conversation thread state, SSE streaming (`askBrainStream`), per-turn model
 * selection, and unsubmitted draft persistence, delegating all UI presentation to
 * modular subcomponents in `@/components/chat`.
 */

import { useState, useRef, useEffect, useCallback, useMemo } from "react";
import {
  ApiError,
  askBrainStream,
  attachBrainStream,
  getActiveRuns,
  getActiveRunStatus,
  getAvailableModels,
  getChatHistory,
  getConversations,
  archiveConversation,
  unarchiveConversation,
  getConversationCaptures,
  createConversation,
  deleteConversation,
  updateConversationTitle,
  autoGenerateConversationTitle,
  stopAndRevertTurn,
  type ActiveRunStatus,
  type BrainStreamCallbacks,
  type ChatHistoryEntry,
  type Conversation,
  type ConversationCaptureSummary,
  type TraceEvent,
  type ModelOption,
} from "@/lib/api";
import {
  ChatSidebar,
  ChatHeader,
  ConversationCacheModal,
  BranchLineageBar,
  ChatMessageThread,
  ChatInputBar,
  useChatBranching,
  FALLBACK_MODELS,
  MODEL_STORAGE_KEY,
  RETIRED_MODEL_REPLACEMENTS,
  ACTIVE_CONV_STORAGE_KEY,
  CHAT_SIDEBAR_COLLAPSED_KEY,
  CHAT_INPUT_COLLAPSED_KEY,
  DRAFT_NEW_KEY,
  loadPersistedDrafts,
  persistDrafts,
  extractTurnModelInfo,
  extractLastUsedModelFromHistory,
  extractTurnCost,
  mapHistoryEntriesToMessages,
  resolveModelOption,
  resolveConversationModelSelection,
  resolveLiveModelLabel,
  type Message,
  type ChatDraftMap,
  type RunModelRef,
} from "@/components/chat";

// Compares SQLite history records against currently rendered messages so focus/poll reconciliations skip no-op re-renders
function historyMatchesMessages(history: ChatHistoryEntry[], current: Message[]): boolean {
  if (history.length !== current.length) return false;
  for (let i = 0; i < history.length; i++) {
    const h = history[i];
    const m = current[i];
    if (
      h.id !== m.id ||
      h.role !== m.role ||
      h.content !== m.content ||
      (h.run_id ?? null) !== (m.runId ?? null) ||
      (h.run_status ?? null) !== (m.runStatus ?? null)
    ) {
      return false;
    }
  }
  return true;
}

// Returns true for premium `"strong"` / `"ultra"` tiers that arm Single-Turn `1× Boost` auto-revert by default
function isHighCostTier(tier?: string | null): boolean {
  return tier === "strong" || tier === "ultra";
}

// Resolves a non-high-cost revert target for Single-Turn Boost (`1× Boost`), staying within the active provider family when possible
function resolveBoostRevertOption(
  options: ModelOption[],
  selectedOpt: ModelOption | undefined,
  preferredBaselineId: string
): ModelOption | undefined {
  const preferred = options.find((m) => m.id === preferredBaselineId);
  if (preferred && !isHighCostTier(preferred.tier)) {
    return preferred;
  }
  const sameProviderMedium = selectedOpt
    ? options.find((m) => m.provider === selectedOpt.provider && m.tier === "medium")
    : undefined;
  return (
    sameProviderMedium ??
    options.find((m) => m.tier === "medium") ??
    options.find((m) => !isHighCostTier(m.tier)) ??
    options[0]
  );
}

export default function ChatPage() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  // archivedConversations: soft-archived threads fetched separately so the main Active sidebar stays decluttered
  const [archivedConversations, setArchivedConversations] = useState<Conversation[]>([]);
  // sidebarView: toggles the conversation sidebar between Active and Archived threads
  const [sidebarView, setSidebarView] = useState<"active" | "archived">("active");
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  // input: externally-driven composer seed value (updated on hydration, thread switch, prompt suggestion, or submit clear)
  const [input, setInput] = useState("");
  // inputSyncId: monotonic counter incremented whenever `ChatPage` programmatically overrides `input` in `ChatInputBar`
  const [inputSyncId, setInputSyncId] = useState<number>(0);
  // drafts: dictionary mapping conversation UUIDs (and DRAFT_NEW_KEY) to unsubmitted typed message drafts
  const [drafts, setDrafts] = useState<ChatDraftMap>({});
  const [loading, setLoading] = useState(false);
  const [liveTrace, setLiveTrace] = useState<TraceEvent[]>([]);
  // isSidebarCollapsed: toggles the left conversation history menu between full width (w-64) and compact rail (w-14)
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState<boolean>(false);
  // isMobileSidebarOpen: controls whether the mobile (< 768px) slide-over conversation drawer overlay is open
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState<boolean>(false);
  // isInputCollapsed: toggles the bottom message bar between full multiline composer and compact collapsed rail
  const [isInputCollapsed, setIsInputCollapsed] = useState<boolean>(false);
  // Per-turn model selection state: catalog of available models from `/api/agents/models` + currently selected tier
  // Defaults everyday Commander turns to `"medium"` (`Gemini 4 Hydrogen` / `Claude Sonnet 5.5`), reserving Strong for explicit boost.
  const [modelOptions, setModelOptions] = useState<ModelOption[]>(FALLBACK_MODELS);
  const [selectedModelTier, setSelectedModelTier] = useState<string>("medium");
  // singleTurnBoost: when True on a `"strong"` selection, automatically reverts to `baselineModelId` right after submission
  const [singleTurnBoost, setSingleTurnBoost] = useState<boolean>(false);
  const [baselineModelId, setBaselineModelId] = useState<string>("medium");
  // Staged image attachments uploaded via composer or clipboard paste for the upcoming turn
  const [pendingImages, setPendingImages] = useState<string[]>([]);
  // activeRunIds: UUIDs of conversations currently executing a background turn on the server (shown as pulsing dots in sidebar)
  const [activeRunIds, setActiveRunIds] = useState<string[]>([]);
  // activeRunModel: model metadata for the currently streaming/re-attached turn so status banner matches even across switches
  const [activeRunModel, setActiveRunModel] = useState<RunModelRef | null>(null);
  // Per-conversation external capture cache state for live ChatHeader count badge and read-only modal
  const [cacheCaptures, setCacheCaptures] = useState<ConversationCaptureSummary[]>([]);
  const [isCacheModalOpen, setIsCacheModalOpen] = useState<boolean>(false);
  const [isCacheLoading, setIsCacheLoading] = useState<boolean>(false);

  const liveTraceRef = useRef<TraceEvent[]>([]);
  // activeConvIdRef / messagesRef / loadingRef / activeRunIdsRef: mirror React state for async timers and focus handlers
  const activeConvIdRef = useRef<string | null>(null);
  const messagesRef = useRef<Message[]>([]);
  const loadingRef = useRef<boolean>(false);
  const activeRunIdsRef = useRef<string[]>([]);
  // modelOptionsRef / selectedModelTierRef / singleTurnBoostRef / baselineModelIdRef: mirror model state for stable stream callbacks
  const modelOptionsRef = useRef<ModelOption[]>(FALLBACK_MODELS);
  const selectedModelTierRef = useRef<string>("medium");
  const singleTurnBoostRef = useRef<boolean>(false);
  const baselineModelIdRef = useRef<string>("medium");
  // conversationsRef / archivedConversationsRef / sidebarViewRef: mirror lists & active tab for async callbacks
  const conversationsRef = useRef<Conversation[]>([]);
  const archivedConversationsRef = useRef<Conversation[]>([]);
  const sidebarViewRef = useRef<"active" | "archived">("active");
  // userOverrodeModelRef: tracks whether user manually picked a model in the active thread so async loads don't clobber it
  const userOverrodeModelRef = useRef<boolean>(false);
  // lastSseActivityAtRef: tracks timestamp of last received SSE chunk/heartbeat to detect half-open or tab-frozen sockets
  const lastSseActivityAtRef = useRef<number>(0);
  // lastCompletedTurnRef: suppresses redundant polling reconciliations right after a clean live 'done' / 'sync_required'
  const lastCompletedTurnRef = useRef<{ convId: string; at: number } | null>(null);
  // missingRunSinceRef: tracks when an active conversation disappeared from /ask/active before SSE settled
  const missingRunSinceRef = useRef<Record<string, number>>({});
  // lastFocusSyncAtRef: throttles simultaneous focus + visibilitychange + online recovery events
  const lastFocusSyncAtRef = useRef<number>(0);
  // currentInputRef: holds the live unsubmitted string in the composer so submit/switch callbacks read it without re-rendering ChatPage on every keystroke
  const currentInputRef = useRef<string>("");
  // draftsRef: mutable ref holding current drafts dictionary to avoid stale closures in event handlers
  const draftsRef = useRef<ChatDraftMap>({});
  // draftPersistTimerRef: debounce timer handle delaying synchronous localStorage writes while the user is actively typing
  const draftPersistTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // inputRef: HTMLTextAreaElement reference allowing programmatic focus management and dynamic height auto-expansion
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<(() => void) | null>(null);
  // isHydratedRef: guards against overwriting saved localStorage drafts with initial empty state during hydration
  const isHydratedRef = useRef<boolean>(false);
  // isInitialLoadDoneRef: guards against premature writes to ACTIVE_CONV_STORAGE_KEY before initial conversations load
  const isInitialLoadDoneRef = useRef<boolean>(false);
  // activeStreamConvIdRef: tracks which conversation thread currently owns an active SSE stream to guard against race conditions
  const activeStreamConvIdRef = useRef<string | null>(null);
  // autoTitleInFlightRef: deduplicates concurrent client-side title sync requests per conversation UUID
  const autoTitleInFlightRef = useRef<Set<string>>(new Set());
  // deletedConvIdsRef: Set<string> tracking UUIDs deleted during this session so concurrent polls/syncs skip stale 404s
  const deletedConvIdsRef = useRef<Set<string>>(new Set());
  // cacheFetchSeqRef: monotonic counter discarding out-of-order capture metadata responses after thread switches
  const cacheFetchSeqRef = useRef<number>(0);

  // Keep mirror refs synchronized with React state after commits
  useEffect(() => {
    activeConvIdRef.current = activeConvId;
  }, [activeConvId]);

  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  useEffect(() => {
    loadingRef.current = loading;
  }, [loading]);

  useEffect(() => {
    activeRunIdsRef.current = activeRunIds;
  }, [activeRunIds]);

  useEffect(() => {
    modelOptionsRef.current = modelOptions;
  }, [modelOptions]);

  useEffect(() => {
    selectedModelTierRef.current = selectedModelTier;
  }, [selectedModelTier]);

  useEffect(() => {
    singleTurnBoostRef.current = singleTurnBoost;
  }, [singleTurnBoost]);

  useEffect(() => {
    conversationsRef.current = conversations;
  }, [conversations]);

  useEffect(() => {
    archivedConversationsRef.current = archivedConversations;
  }, [archivedConversations]);

  useEffect(() => {
    sidebarViewRef.current = sidebarView;
  }, [sidebarView]);

  // Unified deduplicated list across Active + Archived so branch lineage and activeConv lookup always resolve
  const allConversations = useMemo(() => {
    const seen = new Set<string>();
    const merged: Conversation[] = [];
    for (const c of conversations) {
      if (!seen.has(c.id)) {
        seen.add(c.id);
        merged.push(c);
      }
    }
    for (const c of archivedConversations) {
      if (!seen.has(c.id)) {
        seen.add(c.id);
        merged.push(c);
      }
    }
    return merged;
  }, [conversations, archivedConversations]);

  // Programmatically sets the composer input value and increments `inputSyncId` so `ChatInputBar` snaps to `nextText`
  const setProgrammaticInput = useCallback((nextText: string) => {
    currentInputRef.current = nextText;
    setInput(nextText);
    setInputSyncId((prev) => prev + 1);
  }, []);

  // Flushes any pending debounced draft write immediately to localStorage
  const flushDraftPersistence = useCallback(() => {
    if (draftPersistTimerRef.current) {
      clearTimeout(draftPersistTimerRef.current);
      draftPersistTimerRef.current = null;
      persistDrafts(draftsRef.current);
    }
  }, []);

  // Appends newly uploaded image URLs to the staged attachments list
  const handleAddImages = useCallback((urls: string[]) => {
    setPendingImages((prev) => [...prev, ...urls]);
  }, []);

  // Removes a staged image attachment by its index
  const handleRemoveImage = useCallback((index: number) => {
    setPendingImages((prev) => prev.filter((_, i) => i !== index));
  }, []);

  // Applies a conversation's remembered model to the UI selector without overwriting the user's global MODEL_STORAGE_KEY
  const applyConversationModel = useCallback(
    (ref: Pick<RunModelRef, "name" | "tier"> | null | undefined, options?: ModelOption[]): boolean => {
      const activeOptions = options ?? modelOptionsRef.current;
      const matchedId = resolveConversationModelSelection(activeOptions, ref);
      if (!matchedId) return false;
      const matchedOpt = activeOptions.find((m) => m.id === matchedId);
      if (matchedOpt && !isHighCostTier(matchedOpt.tier)) {
        baselineModelIdRef.current = matchedId;
        setBaselineModelId(matchedId);
      }
      singleTurnBoostRef.current = false;
      setSingleTurnBoost(false);
      selectedModelTierRef.current = matchedId;
      setSelectedModelTier(matchedId);
      return true;
    },
    []
  );

  // Fetch conversations, selectable model catalog, and restore draft state on mount
  useEffect(() => {
    queueMicrotask(() => {
      try {
        const savedTier = localStorage.getItem(MODEL_STORAGE_KEY);
        if (savedTier) {
          const normalizedSaved = RETIRED_MODEL_REPLACEMENTS[savedTier.toLowerCase()] ?? savedTier;
          setSelectedModelTier(normalizedSaved);
          const savedOpt = modelOptionsRef.current.find((m) => m.id === normalizedSaved);
          if (savedOpt && !isHighCostTier(savedOpt.tier)) {
            baselineModelIdRef.current = normalizedSaved;
            setBaselineModelId(normalizedSaved);
          }
        }
      } catch {
        // Ignore storage access errors in restricted browser contexts
      }

      // Restore unsubmitted chat drafts mapped per conversation ID from localStorage
      const initialDrafts = loadPersistedDrafts();
      draftsRef.current = initialDrafts;
      setDrafts(initialDrafts);

      let savedActiveConv: string | null = null;
      try {
        savedActiveConv = localStorage.getItem(ACTIVE_CONV_STORAGE_KEY);
      } catch {
        // Gracefully ignore storage quota / access errors in private browsing contexts
      }

      // Optimistically restore active conversation's draft (or new chat draft) during hydration
      if (savedActiveConv && savedActiveConv !== "__new__" && initialDrafts[savedActiveConv]) {
        setProgrammaticInput(initialDrafts[savedActiveConv]);
      } else if (initialDrafts[DRAFT_NEW_KEY]) {
        setProgrammaticInput(initialDrafts[DRAFT_NEW_KEY]);
      }

      // Restore left conversation history sidebar collapse state from localStorage so panel choice survives tab navigation
      try {
        const savedSidebarCollapsed = localStorage.getItem(CHAT_SIDEBAR_COLLAPSED_KEY);
        if (savedSidebarCollapsed !== null) {
          setIsSidebarCollapsed(savedSidebarCollapsed === "true");
        }
      } catch {
        // Gracefully fall back to default expanded state if storage is inaccessible
      }

      // Restore bottom message bar collapse state from localStorage so panel choice survives tab navigation
      try {
        const savedInputCollapsed = localStorage.getItem(CHAT_INPUT_COLLAPSED_KEY);
        if (savedInputCollapsed !== null) {
          setIsInputCollapsed(savedInputCollapsed === "true");
        }
      } catch {
        // Gracefully fall back to default expanded state if storage is inaccessible
      }
      isHydratedRef.current = true;
    });

    getAvailableModels()
      .then((catalog) => {
        if (catalog.models && catalog.models.length > 0) {
          modelOptionsRef.current = catalog.models;
          setModelOptions(catalog.models);
        }
        const effectiveOptions =
          catalog.models && catalog.models.length > 0 ? catalog.models : modelOptionsRef.current;

        // If conversations resolved first, prefer the active thread's remembered model over global localStorage fallback
        let appliedConversationModel = false;
        if (!userOverrodeModelRef.current) {
          const currentConvId = activeConvIdRef.current;
          const activeConvRecord = currentConvId
            ? conversationsRef.current.find((c) => c.id === currentConvId) ??
              archivedConversationsRef.current.find((c) => c.id === currentConvId)
            : undefined;
          if (activeConvRecord) {
            appliedConversationModel = applyConversationModel(
              { name: activeConvRecord.last_model_name, tier: activeConvRecord.last_model_tier },
              effectiveOptions
            );
          }
        }

        // Migrate retired Anthropic 4.5 localStorage IDs to 5.5 successors and fall back to backend default_tier if unmapped
        try {
          const savedTier = localStorage.getItem(MODEL_STORAGE_KEY);
          const migratedTier = savedTier ? RETIRED_MODEL_REPLACEMENTS[savedTier.toLowerCase()] : undefined;
          if (migratedTier && effectiveOptions.some((m) => m.id === migratedTier)) {
            localStorage.setItem(MODEL_STORAGE_KEY, migratedTier);
            if (!appliedConversationModel && !userOverrodeModelRef.current) {
              const migratedOpt = effectiveOptions.find((m) => m.id === migratedTier);
              if (migratedOpt && !isHighCostTier(migratedOpt.tier)) {
                baselineModelIdRef.current = migratedTier;
                setBaselineModelId(migratedTier);
              }
              selectedModelTierRef.current = migratedTier;
              setSelectedModelTier(migratedTier);
            }
          } else if (
            !appliedConversationModel &&
            !userOverrodeModelRef.current &&
            (!savedTier || !effectiveOptions.some((m) => m.id === savedTier)) &&
            catalog.default_tier
          ) {
            const defOpt = effectiveOptions.find((m) => m.id === catalog.default_tier);
            if (defOpt && !isHighCostTier(defOpt.tier)) {
              baselineModelIdRef.current = catalog.default_tier;
              setBaselineModelId(catalog.default_tier);
            }
            selectedModelTierRef.current = catalog.default_tier;
            setSelectedModelTier(catalog.default_tier);
          }
        } catch {
          if (!appliedConversationModel && !userOverrodeModelRef.current && catalog.default_tier) {
            selectedModelTierRef.current = catalog.default_tier;
            setSelectedModelTier(catalog.default_tier);
          }
        }
      })
      .catch((err) => console.error("Failed to load available models:", err));

    getActiveRuns()
      .then((res) => setActiveRunIds(res.active_runs.map((r) => r.conversation_id)))
      .catch(() => {});

    Promise.all([getConversations(), getConversations({ archivedOnly: true })])
      .then(([convos, archivedConvos]) => {
        conversationsRef.current = convos;
        setConversations(convos);
        archivedConversationsRef.current = archivedConvos;
        setArchivedConversations(archivedConvos);

        let urlConvId: string | null = null;
        try {
          const params = new URLSearchParams(window.location.search);
          urlConvId = params.get("conv")?.trim() || null;
        } catch {
          // Ignore URL parsing errors
        }

        let savedActiveConv: string | null = null;
        try {
          savedActiveConv = localStorage.getItem(ACTIVE_CONV_STORAGE_KEY);
        } catch {
          // Ignore storage access errors
        }

        // Prefer explicit `?conv=<uuid>` deep link (e.g. jumped from HITL Queue provenance pill) over persisted localStorage thread
        const preferredConvId = urlConvId || savedActiveConv;

        const matchedActive =
          preferredConvId && preferredConvId !== "__new__"
            ? convos.find((c) => c.id === preferredConvId)
            : undefined;
        const matchedArchived =
          preferredConvId && preferredConvId !== "__new__" && !matchedActive
            ? archivedConvos.find((c) => c.id === preferredConvId)
            : undefined;

        const targetConv = matchedActive ?? matchedArchived ?? (convos.length > 0 ? convos[0] : undefined);
        if (targetConv) {
          if (matchedArchived) {
            sidebarViewRef.current = "archived";
            setSidebarView("archived");
          }
          const targetId = targetConv.id;
          activeConvIdRef.current = targetId;
          setActiveConvId(targetId);
          setProgrammaticInput(draftsRef.current[targetId] ?? "");
          if (!userOverrodeModelRef.current) {
            applyConversationModel(
              { name: targetConv.last_model_name, tier: targetConv.last_model_tier },
              modelOptionsRef.current
            );
          }
          try {
            localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, targetId);
          } catch {
            // Ignore storage quota errors
          }
        } else {
          activeConvIdRef.current = null;
          setActiveConvId(null);
          setProgrammaticInput(draftsRef.current[DRAFT_NEW_KEY] ?? "");
        }
        isInitialLoadDoneRef.current = true;
      })
      .catch((err) => {
        // Prevent unhandled promise rejection and ensure initial load flag clears if backend is unreachable
        console.error("Failed to load conversations:", err);
        isInitialLoadDoneRef.current = true;
      });
  }, [setProgrammaticInput, applyConversationModel]);

  // Persist user's per-turn model selection preference and arm `1× Boost` auto-revert when escalating to Strong or Ultra
  const handleSelectModelTier = useCallback((tierId: string) => {
    userOverrodeModelRef.current = true;
    const chosenOpt = modelOptionsRef.current.find((m) => m.id === tierId);
    const isStrongChoice = isHighCostTier(chosenOpt?.tier);

    if (isStrongChoice) {
      // Escalating to Strong arms `1× Boost` by default so follow-up turns auto-revert to the baseline fast/medium model
      const revertOpt = resolveBoostRevertOption(
        modelOptionsRef.current,
        chosenOpt,
        baselineModelIdRef.current
      );
      if (revertOpt) {
        baselineModelIdRef.current = revertOpt.id;
        setBaselineModelId(revertOpt.id);
      }
      singleTurnBoostRef.current = true;
      setSingleTurnBoost(true);
      try {
        localStorage.setItem(MODEL_STORAGE_KEY, baselineModelIdRef.current);
      } catch {
        // Ignore storage quota errors
      }
    } else {
      baselineModelIdRef.current = tierId;
      setBaselineModelId(tierId);
      singleTurnBoostRef.current = false;
      setSingleTurnBoost(false);
      try {
        localStorage.setItem(MODEL_STORAGE_KEY, tierId);
      } catch {
        // Ignore storage quota errors
      }
    }

    selectedModelTierRef.current = tierId;
    setSelectedModelTier(tierId);
    inputRef.current?.focus();
  }, []);

  // Toggles between one-shot `1× Boost` auto-revert and sticky Strong pinning for the active thread
  const handleToggleSingleTurnBoost = useCallback(() => {
    const nextBoost = !singleTurnBoostRef.current;
    singleTurnBoostRef.current = nextBoost;
    setSingleTurnBoost(nextBoost);

    if (nextBoost) {
      const activeOpt = modelOptionsRef.current.find((m) => m.id === selectedModelTierRef.current);
      const revertOpt = resolveBoostRevertOption(
        modelOptionsRef.current,
        activeOpt,
        baselineModelIdRef.current
      );
      if (revertOpt) {
        baselineModelIdRef.current = revertOpt.id;
        setBaselineModelId(revertOpt.id);
      }
    }

    try {
      localStorage.setItem(
        MODEL_STORAGE_KEY,
        nextBoost ? baselineModelIdRef.current : selectedModelTierRef.current
      );
    } catch {
      // Ignore storage quota errors
    }
    inputRef.current?.focus();
  }, []);

  // Fetches active and archived conversations from SQLite and filters out UUIDs already deleted locally during this session
  const reloadVisibleConversations = useCallback(() => {
    return Promise.all([getConversations(), getConversations({ archivedOnly: true })]).then(
      ([activeList, archivedList]) => {
        const visibleActive = activeList.filter((c) => !deletedConvIdsRef.current.has(c.id));
        const visibleArchived = archivedList.filter((c) => !deletedConvIdsRef.current.has(c.id));
        conversationsRef.current = visibleActive;
        setConversations(visibleActive);
        archivedConversationsRef.current = visibleArchived;
        setArchivedConversations(visibleArchived);
        return [...visibleActive, ...visibleArchived];
      }
    );
  }, []);

  // Handles expected 404 deletion races silently and reconciles sidebar state on title mutation failures
  const handleTitleMutationError = useCallback(
    (convId: string, err: unknown, warnMessage: string, reconcileAlways: boolean) => {
      if (err instanceof ApiError && err.status === 404) {
        deletedConvIdsRef.current.add(convId);
        reloadVisibleConversations().catch(() => {});
        return;
      }
      console.warn(warnMessage, err);
      if (reconcileAlways) {
        reloadVisibleConversations().catch(() => {});
      }
    },
    [reloadVisibleConversations]
  );

  // Refreshes the sidebar conversation list and automatically syncs any newly completed placeholder titles
  // (`title_source === "placeholder"`) with the backend's Turn-1 auto-title job (`force=false` coalesces without duplicate LLM calls)
  const refreshConversationsAndSyncTitles = useCallback((candidateIds?: string[]) => {
    reloadVisibleConversations()
      .then((visibleList) => {
        const targets = visibleList.filter((c) => {
          if (c.title_source !== "placeholder") return false;
          if (candidateIds && !candidateIds.includes(c.id)) return false;
          if (deletedConvIdsRef.current.has(c.id)) return false;
          return !autoTitleInFlightRef.current.has(c.id);
        });
        for (const conv of targets) {
          autoTitleInFlightRef.current.add(conv.id);
          autoGenerateConversationTitle(conv.id, false)
            .then((titleRes) => {
              // Drop stale title responses if the user deleted this thread before auto-title returned
              if (deletedConvIdsRef.current.has(conv.id)) return;
              if (titleRes.title && (titleRes.status === "updated" || titleRes.status === "unchanged")) {
                const nextTitleSource =
                  titleRes.status === "updated" && !titleRes.fallback ? "auto" : undefined;
                setConversations((prev) =>
                  prev.map((c) =>
                    c.id === conv.id
                      ? {
                          ...c,
                          title: titleRes.title!,
                          title_source: nextTitleSource ?? c.title_source,
                        }
                      : c
                  )
                );
                setArchivedConversations((prev) =>
                  prev.map((c) =>
                    c.id === conv.id
                      ? {
                          ...c,
                          title: titleRes.title!,
                          title_source: nextTitleSource ?? c.title_source,
                        }
                      : c
                  )
                );
              }
            })
            .catch((err) => {
              // Suppress expected 404s when a conversation is deleted concurrently; warn (not error) on transient sync failures
              if (deletedConvIdsRef.current.has(conv.id) || (err instanceof ApiError && err.status === 404)) {
                return;
              }
              console.warn("Failed to sync auto-generated conversation title:", err);
            })
            .finally(() => {
              autoTitleInFlightRef.current.delete(conv.id);
            });
        }
      })
      .catch(() => {});
  }, [reloadVisibleConversations]);

  // Refreshes lightweight external capture metadata (`cache://...` count & list) for `convId`
  // Monotonic `cacheFetchSeqRef` discards stale responses if the user switches threads mid-request
  const refreshConversationCaptures = useCallback(async (convId: string) => {
    if (!convId || deletedConvIdsRef.current.has(convId)) return;
    const seq = ++cacheFetchSeqRef.current;
    setIsCacheLoading(true);
    try {
      const res = await getConversationCaptures(convId);
      if (
        activeConvIdRef.current !== convId ||
        cacheFetchSeqRef.current !== seq ||
        deletedConvIdsRef.current.has(convId)
      ) {
        return;
      }
      setCacheCaptures(res.captures);
    } catch (err) {
      console.error("Failed to fetch conversation captures:", err);
    } finally {
      if (cacheFetchSeqRef.current === seq) {
        setIsCacheLoading(false);
      }
    }
  }, []);

  // Helper building unified SSE stream callbacks shared between fresh submissions and mid-turn re-attachments
  const createStreamCallbacks = useCallback(
    (
      targetConvId: string,
      options?: {
        fallbackModelTier?: string | null;
        fallbackModelName?: string | null;
        reconnectAttempt?: number;
        minReplyHistoryLength?: number;
        persistModelSelection?: boolean;
      }
    ): BrainStreamCallbacks => {
      // Recursive inner builder avoids self-referencing the outer `useCallback` binding before initialization
      const buildCallbacks = (attempt: number, attemptOptions?: typeof options): BrainStreamCallbacks => {
        const minReplyLen = attemptOptions?.minReplyHistoryLength;

        const hasCommittedAssistantReply = (history: ChatHistoryEntry[]) => {
          const lastEntry = history[history.length - 1];
          if (!lastEntry || lastEntry.role !== "assistant") return false;
          return minReplyLen === undefined || history.length >= minReplyLen;
        };

        // Clear local live stream flags and optionally remove thread from sidebar active indicator
        const finishLocalStream = (clearActiveRunBadge: boolean) => {
          delete missingRunSinceRef.current[targetConvId];
          setLiveTrace([]);
          liveTraceRef.current = [];
          setLoading(false);
          setActiveRunModel(null);
          activeStreamConvIdRef.current = null;
          abortRef.current = null;
          if (clearActiveRunBadge) {
            setActiveRunIds((prev) => prev.filter((id) => id !== targetConvId));
          }
        };

        // Resolve history ground-truth and synchronize UI state after completion or sync fallback
        const reconcileHistoryFromServer = async () => {
          const history = await getChatHistory(targetConvId);
          if (activeConvIdRef.current !== targetConvId) return;
          setMessages(mapHistoryEntriesToMessages(history));
          lastCompletedTurnRef.current = { convId: targetConvId, at: Date.now() };
          finishLocalStream(true);
          inputRef.current?.focus();
          refreshConversationsAndSyncTitles([targetConvId]);
          void refreshConversationCaptures(targetConvId);
        };

        return {
          onActivity: () => {
            if (activeStreamConvIdRef.current === targetConvId) {
              lastSseActivityAtRef.current = Date.now();
            }
          },
          onTrace: (event) => {
            // Guard against stale stream callbacks if the user switched conversations
            if (activeStreamConvIdRef.current !== targetConvId) return;
            lastSseActivityAtRef.current = Date.now();

            setLiveTrace((prev) => {
              // Deduplicate events by id to protect against re-deliveries or duplicate stream packets
              if (event.id && prev.some((e) => e.id === event.id)) {
                return prev;
              }
              const newTrace = [...prev, event];
              liveTraceRef.current = newTrace;
              return newTrace;
            });

            const toolName = event.type === "tool_result" ? String(event.data?.tool ?? "") : "";
            // Immediately surface newly spawned conversations in ChatSidebar & BranchLineageBar while a multi-subagent sweep runs
            if (toolName === "spawn_conversation") {
              refreshConversationsAndSyncTitles();
            }
            // Refresh live Cache header badge whenever an external capture reader completes mid-turn
            if (
              toolName === "read_browser_tabs" ||
              toolName === "read_webpage" ||
              toolName === "fetch_emails" ||
              toolName === "get_youtube_transcript"
            ) {
              void refreshConversationCaptures(targetConvId);
            }
          },
          onDone: (event) => {
            setActiveRunIds((prev) => prev.filter((id) => id !== targetConvId));
            // Guard against applying final response if user switched away to a different conversation
            if (activeStreamConvIdRef.current !== targetConvId) return;

            const doneEvt = event as unknown as Record<string, unknown>;
            // If Stop & Revert halted execution cleanly (e.g. triggered from another tab), reload clean DB state
            if (doneEvt.stopped) {
              reconcileHistoryFromServer().catch(() => finishLocalStream(true));
              return;
            }

            const currentOptions = modelOptionsRef.current;
            const fallbackTier = attemptOptions?.fallbackModelTier ?? selectedModelTierRef.current;
            // Match concrete model name before tier ID so cross-provider tiers (e.g. Anthropic "low" vs Gemini "low") never collide
            const matchedOpt =
              resolveModelOption(currentOptions, {
                name: attemptOptions?.fallbackModelName,
                tier: fallbackTier,
              }) ?? currentOptions[0];
            const { modelTier, modelName } = extractTurnModelInfo(
              liveTraceRef.current,
              (doneEvt.model_tier as string | null) ?? null,
              (doneEvt.model_name as string | null) ?? null
            );
            const effectiveTier = modelTier ?? attemptOptions?.fallbackModelTier ?? matchedOpt?.tier ?? fallbackTier;
            const effectiveName = modelName ?? attemptOptions?.fallbackModelName ?? matchedOpt?.model_name ?? null;
            const costUsd =
              (typeof doneEvt.cost_usd === "number" ? doneEvt.cost_usd : null) ??
              extractTurnCost(liveTraceRef.current, null, effectiveName, effectiveTier);
            const userMsgId = typeof doneEvt.user_message_id === "number" ? doneEvt.user_message_id : undefined;
            const assistantMsgId =
              typeof doneEvt.assistant_message_id === "number" ? doneEvt.assistant_message_id : undefined;

            const assistantMsg: Message = {
              id: assistantMsgId,
              role: "assistant",
              content: event.response ?? "",
              timestamp: new Date(event.timestamp),
              agent: doneEvt.agent as string | undefined,
              domain: (doneEvt.domain as string | null) ?? null,
              confidence: (doneEvt.confidence as number | null) ?? null,
              modelTier: effectiveTier,
              modelName: effectiveName,
              costUsd,
              trace: liveTraceRef.current,
              hasTrace: liveTraceRef.current.length > 0,
              runId: typeof doneEvt.run_id === "string" ? doneEvt.run_id : null,
              runStatus: "done",
            };
            setMessages((msgs) => {
              // Avoid appending duplicate bubble if history reconciliation already loaded this message ID
              if (assistantMsgId !== undefined && msgs.some((m) => m.id === assistantMsgId)) {
                return msgs;
              }
              const updated = [...msgs];
              // Attach the SQLite `user_message_id` to the user prompt that initiated this turn
              if (userMsgId !== undefined && updated.length > 0 && updated[updated.length - 1].role === "user") {
                updated[updated.length - 1] = { ...updated[updated.length - 1], id: userMsgId };
              }
              return [...updated, assistantMsg];
            });
            lastCompletedTurnRef.current = { convId: targetConvId, at: Date.now() };
            finishLocalStream(true);
            inputRef.current?.focus();
            if (attemptOptions?.persistModelSelection !== false) {
              setConversations((prev) => {
                const next = prev.map((c) =>
                  c.id === targetConvId
                    ? { ...c, last_model_tier: effectiveTier, last_model_name: effectiveName }
                    : c
                );
                conversationsRef.current = next;
                return next;
              });
            }
            refreshConversationsAndSyncTitles([targetConvId]);
            void refreshConversationCaptures(targetConvId);
          },
          onSyncRequired: () => {
            setActiveRunIds((prev) => prev.filter((id) => id !== targetConvId));
            if (activeStreamConvIdRef.current !== targetConvId) return;
            reconcileHistoryFromServer().catch(() => finishLocalStream(true));
          },
          onError: async (errorMessage) => {
            // Guard against applying errors if user switched away to a different conversation
            if (activeStreamConvIdRef.current !== targetConvId) return;

            // Step 1: Probe backend run status (retrying briefly across transient restarts/network blips)
            let activeStatus: ActiveRunStatus | null = null;
            for (let probe = 0; probe < 3; probe++) {
              try {
                activeStatus = await getActiveRunStatus(targetConvId);
                break;
              } catch {
                if (probe < 2) {
                  await new Promise((resolve) => setTimeout(resolve, 1500));
                  if (activeStreamConvIdRef.current !== targetConvId) return;
                }
              }
            }

            if (activeStreamConvIdRef.current !== targetConvId) return;
            if (activeStatus?.active && attempt < 12) {
              const backoffMs = Math.min(5000, Math.round(1000 * Math.pow(1.4, attempt)));
              await new Promise((resolve) => setTimeout(resolve, backoffMs));
              if (activeStreamConvIdRef.current !== targetConvId) return;
              // Reset and replay clean server backlog so re-attached steps have zero gaps or duplicates
              setLiveTrace([]);
              liveTraceRef.current = [];
              lastSseActivityAtRef.current = Date.now();
              const reattachAbort = attachBrainStream(
                targetConvId,
                buildCallbacks(attempt + 1, {
                  ...attemptOptions,
                  fallbackModelTier: activeStatus.model_tier ?? attemptOptions?.fallbackModelTier,
                  fallbackModelName: activeStatus.model_name ?? attemptOptions?.fallbackModelName,
                })
              );
              if (activeStreamConvIdRef.current !== targetConvId) {
                reattachAbort();
                return;
              }
              abortRef.current = reattachAbort;
              return;
            }

            setActiveRunIds((prev) => prev.filter((id) => id !== targetConvId));

            // Step 2: Check if the backend finished and logged a new assistant response to chats.db
            try {
              const history = await getChatHistory(targetConvId);
              if (activeStreamConvIdRef.current !== targetConvId) return;
              if (hasCommittedAssistantReply(history)) {
                setMessages(mapHistoryEntriesToMessages(history));
                lastCompletedTurnRef.current = { convId: targetConvId, at: Date.now() };
                finishLocalStream(true);
                inputRef.current?.focus();
                refreshConversationsAndSyncTitles([targetConvId]);
                void refreshConversationCaptures(targetConvId);
                return;
              }
            } catch {
              // Ignore history check error and fall back to polling
            }

            // Step 3: Poll up to 5 times (every 2s) in case the background thread is finishing its DB commit
            let recovered = false;
            for (let pollIdx = 0; pollIdx < 5; pollIdx++) {
              await new Promise((resolve) => setTimeout(resolve, 2000));
              if (activeStreamConvIdRef.current !== targetConvId) return;
              try {
                const polled = await getChatHistory(targetConvId);
                if (activeStreamConvIdRef.current !== targetConvId) return;
                if (hasCommittedAssistantReply(polled)) {
                  setMessages(mapHistoryEntriesToMessages(polled));
                  lastCompletedTurnRef.current = { convId: targetConvId, at: Date.now() };
                  finishLocalStream(true);
                  inputRef.current?.focus();
                  refreshConversationsAndSyncTitles([targetConvId]);
                  void refreshConversationCaptures(targetConvId);
                  recovered = true;
                  break;
                }
              } catch {
                // Continue polling
              }
            }

            if (!recovered && activeStreamConvIdRef.current === targetConvId) {
              const currentOptions = modelOptionsRef.current;
              const fallbackTier = attemptOptions?.fallbackModelTier ?? selectedModelTierRef.current;
              // Match concrete model name before tier ID so cross-provider tiers (e.g. Anthropic "low" vs Gemini "low") never collide
              const matchedOpt =
                resolveModelOption(currentOptions, {
                  name: attemptOptions?.fallbackModelName,
                  tier: fallbackTier,
                }) ?? currentOptions[0];
              const errorMsg: Message = {
                role: "assistant",
                content: `❌ ${errorMessage}`,
                timestamp: new Date(),
                modelTier: attemptOptions?.fallbackModelTier ?? matchedOpt?.tier ?? fallbackTier,
                modelName: attemptOptions?.fallbackModelName ?? matchedOpt?.model_name ?? null,
                trace: liveTraceRef.current.length > 0 ? liveTraceRef.current : undefined,
                hasTrace: liveTraceRef.current.length > 0,
              };
              setMessages((msgs) => [...msgs, errorMsg]);
              finishLocalStream(true);
              inputRef.current?.focus();
            }
          },
        };
      };

      return buildCallbacks(options?.reconnectAttempt ?? 0, options);
    },
    [refreshConversationsAndSyncTitles, refreshConversationCaptures]
  );

  // Loads persisted history for `convId` and seamlessly re-attaches the live Thinking Panel if a background run is active
  const syncConversation = useCallback(
    async (
      convId: string,
      isCancelled?: () => boolean,
      options?: { forceReattach?: boolean; syncModelFromRemote?: boolean }
    ) => {
      if (deletedConvIdsRef.current.has(convId)) return;
      try {
        // Query active-run status BEFORE history so post-completion SQLite commits are never missed in a race window
        const fallbackStatus: ActiveRunStatus = { active: false, conversation_id: convId };
        const [activeStatus, activeListRes] = await Promise.all([
          getActiveRunStatus(convId).catch(() => fallbackStatus),
          getActiveRuns().catch(() => null),
        ]);
        if (isCancelled?.() || deletedConvIdsRef.current.has(convId) || activeConvIdRef.current !== convId) return;

        if (activeListRes) {
          setActiveRunIds(activeListRes.active_runs.map((r) => r.conversation_id));
        }

        const history = await getChatHistory(convId);
        if (isCancelled?.() || deletedConvIdsRef.current.has(convId) || activeConvIdRef.current !== convId) return;

        if (!historyMatchesMessages(history, messagesRef.current)) {
          setMessages(mapHistoryEntriesToMessages(history));
        }
        void refreshConversationCaptures(convId);

        // Guard against the sub-millisecond case where the run persisted its assistant reply right before history read
        const alreadyCommittedAssistant =
          activeStatus.active &&
          typeof activeStatus.user_message_id === "number" &&
          history.some(
            (m) =>
              m.role === "assistant" &&
              typeof m.id === "number" &&
              m.id > activeStatus.user_message_id!
          );

        // Sync remembered model from conversation baseline or active run on thread switches/initial load
        // (never on background polls or window focus, and never overriding a manual dropdown pick or 1× Boost revert)
        if (options?.syncModelFromRemote && !userOverrodeModelRef.current) {
          const convRecord =
            conversationsRef.current.find((c) => c.id === convId) ??
            archivedConversationsRef.current.find((c) => c.id === convId);
          if (
            activeStatus.active &&
            !alreadyCommittedAssistant &&
            (activeStatus.model_name || activeStatus.model_tier) &&
            !(convRecord?.last_model_name || convRecord?.last_model_tier)
          ) {
            applyConversationModel(
              { name: activeStatus.model_name, tier: activeStatus.model_tier },
              modelOptionsRef.current
            );
          } else if (convRecord?.last_model_name || convRecord?.last_model_tier) {
            applyConversationModel(
              { name: convRecord.last_model_name, tier: convRecord.last_model_tier },
              modelOptionsRef.current
            );
          } else {
            const lastFromHistory = extractLastUsedModelFromHistory(history);
            if (lastFromHistory) {
              applyConversationModel(lastFromHistory, modelOptionsRef.current);
            }
          }
        }

        if (activeStatus.active && !alreadyCommittedAssistant) {
          // Guard against racing with an already healthy stream on this same conversation unless caller requested stale recovery
          if (activeStreamConvIdRef.current === convId) {
            if (!options?.forceReattach) return;
            abortRef.current?.();
            abortRef.current = null;
            activeStreamConvIdRef.current = null;
          }

          activeStreamConvIdRef.current = convId;
          lastSseActivityAtRef.current = Date.now();
          delete missingRunSinceRef.current[convId];
          setActiveRunModel({
            tier: activeStatus.model_tier ?? null,
            name: activeStatus.model_name ?? null,
            label: activeStatus.model_label ?? null,
          });
          setLiveTrace([]);
          liveTraceRef.current = [];
          setLoading(true);

          const abort = attachBrainStream(
            convId,
            createStreamCallbacks(convId, {
              fallbackModelTier: activeStatus.model_tier ?? null,
              fallbackModelName: activeStatus.model_name ?? null,
              minReplyHistoryLength: history.length + 1,
            })
          );
          if (isCancelled?.() || deletedConvIdsRef.current.has(convId) || activeConvIdRef.current !== convId) {
            abort();
            return;
          }
          abortRef.current = abort;
        } else {
          // Ensure any hung/orphaned stream state for this conversation clears cleanly now that server run is done
          if (activeStreamConvIdRef.current === convId) {
            abortRef.current?.();
            abortRef.current = null;
            activeStreamConvIdRef.current = null;
          }
          delete missingRunSinceRef.current[convId];
          setLiveTrace([]);
          liveTraceRef.current = [];
          setActiveRunModel(null);
          setLoading(false);
        }
      } catch (err) {
        if (!isCancelled?.()) {
          console.error("Failed to load chat history:", err);
          setLoading(false);
        }
      }
    },
    [createStreamCallbacks, refreshConversationCaptures, applyConversationModel]
  );

  // Reset cache modal & list when switching threads, then load lightweight metadata for the active thread
  useEffect(() => {
    let cancelled = false;
    // Advance sequence token immediately so in-flight responses from prior threads are discarded
    cacheFetchSeqRef.current += 1;
    queueMicrotask(() => {
      if (cancelled) return;
      setIsCacheModalOpen(false);
      setCacheCaptures([]);
      if (!activeConvId) {
        setIsCacheLoading(false);
        return;
      }
      void refreshConversationCaptures(activeConvId);
    });
    return () => {
      cancelled = true;
    };
  }, [activeConvId, refreshConversationCaptures]);

  // Fetch messages and re-attach any live run when active conversation changes
  useEffect(() => {
    if (!activeConvId) {
      queueMicrotask(() => {
        setMessages([]);
        setActiveRunModel(null);
      });
      return;
    }

    // If an SSE agent response stream is actively in-flight for this thread (e.g. just initiated in handleSubmit),
    // do not let initial history fetch wipe out live streaming messages or reset loading state
    if (activeStreamConvIdRef.current === activeConvId) {
      return;
    }

    let cancelled = false;
    void syncConversation(activeConvId, () => cancelled, { syncModelFromRemote: true });
    return () => {
      cancelled = true;
    };
  }, [activeConvId, syncConversation]);

  // Auto-focus input when switching conversations
  useEffect(() => {
    inputRef.current?.focus();
  }, [activeConvId]);

  // Persist active conversation ID so switching Nexus tabs (e.g., Chat -> Brain Explorer -> Chat) restores the same active chat
  useEffect(() => {
    // Guard against running before initial hydration and conversation resolution completes
    if (!isInitialLoadDoneRef.current) return;
    try {
      if (activeConvId) {
        localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, activeConvId);
      } else {
        localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, "__new__");
      }
    } catch {
      // Gracefully ignore storage quota / access errors in private browsing contexts
    }
  }, [activeConvId]);

  // Watchdog polling `/api/agents/ask/active` whenever runs are in flight or local state is loading,
  // syncing finished turns automatically if a background/stalled/cross-device SSE stream missed `done`
  useEffect(() => {
    if (activeRunIds.length === 0 && !loading) return;

    let cancelled = false;
    const pollActiveRuns = async () => {
      try {
        const res = await getActiveRuns();
        if (cancelled) return;

        const nextIds = res.active_runs.map((r) => r.conversation_id);
        const prevIds = activeRunIdsRef.current;
        const finishedIds = prevIds.filter((id) => !nextIds.includes(id));

        const idsChanged =
          prevIds.length !== nextIds.length ||
          prevIds.some((id) => !nextIds.includes(id)) ||
          nextIds.some((id) => !prevIds.includes(id));
        if (idsChanged) {
          setActiveRunIds(nextIds);
        }
        if (finishedIds.length > 0) {
          void refreshConversationsAndSyncTitles(finishedIds);
        }

        const convId = activeConvIdRef.current;
        if (!convId) return;

        if (nextIds.includes(convId)) {
          delete missingRunSinceRef.current[convId];
          // Attach automatically if this thread started executing from another client (e.g. phone/Telegram)
          if (!loadingRef.current && activeStreamConvIdRef.current !== convId) {
            void syncConversation(convId);
            return;
          }
          // Self-heal if our open SSE socket missed 2+ backend 10s keepalives while run is still active
          if (
            loadingRef.current &&
            activeStreamConvIdRef.current === convId &&
            lastSseActivityAtRef.current > 0 &&
            Date.now() - lastSseActivityAtRef.current > 20_000
          ) {
            void syncConversation(convId, undefined, { forceReattach: true });
          }
          return;
        }

        // `convId` is not active on the server; reconcile if UI is still loading or missed a remote completion
        const justDoneViaSse =
          lastCompletedTurnRef.current?.convId === convId &&
          Date.now() - lastCompletedTurnRef.current.at < 15_000;

        if (loadingRef.current || (finishedIds.includes(convId) && !justDoneViaSse)) {
          const now = Date.now();
          const firstMissing = missingRunSinceRef.current[convId] ?? now;
          missingRunSinceRef.current[convId] = firstMissing;

          const socketWentSilent =
            lastSseActivityAtRef.current > 0 && now - lastSseActivityAtRef.current >= 15_000;
          // Allow ~2.5s grace for initial POST registration or same-tick 'done' frames before forcing DB sync
          if (now - firstMissing >= 2500 || socketWentSilent || activeStreamConvIdRef.current !== convId) {
            delete missingRunSinceRef.current[convId];
            void syncConversation(convId, undefined, { forceReattach: true });
          }
        }
      } catch {
        // Ignore transient network failures during background active-run checks
      }
    };

    const timer = setInterval(() => {
      void pollActiveRuns();
    }, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [activeRunIds.length, loading, syncConversation, refreshConversationsAndSyncTitles]);

  // Recover stalled/completed conversations when the tab becomes visible, window regains focus, or network comes online
  useEffect(() => {
    const recoverActiveView = async () => {
      const now = Date.now();
      if (now - lastFocusSyncAtRef.current < 800) return;
      lastFocusSyncAtRef.current = now;

      // Refresh global active indicators and sidebar list cleanly
      getActiveRuns()
        .then((res) => {
          const nextIds = res.active_runs.map((r) => r.conversation_id);
          const prevIds = activeRunIdsRef.current;
          const finishedIds = prevIds.filter((id) => !nextIds.includes(id));
          if (finishedIds.length > 0) {
            void refreshConversationsAndSyncTitles(finishedIds);
          }
          setActiveRunIds(nextIds);
        })
        .catch(() => {});

      const convId = activeConvIdRef.current;
      if (!convId) return;

      try {
        const status = await getActiveRunStatus(convId);
        if (activeConvIdRef.current !== convId) return;

        if (!status.active) {
          if (loadingRef.current || activeStreamConvIdRef.current === convId) {
            if (abortRef.current) {
              abortRef.current();
              abortRef.current = null;
            }
            activeStreamConvIdRef.current = null;
          }
          await syncConversation(convId);
          void refreshConversationsAndSyncTitles([convId]);
        } else {
          // Run is still executing on server: attach if unattached, or re-attach if the socket froze while away
          const socketStale =
            lastSseActivityAtRef.current > 0 && Date.now() - lastSseActivityAtRef.current > 15_000;
          if (!loadingRef.current || activeStreamConvIdRef.current !== convId) {
            await syncConversation(convId);
          } else if (socketStale) {
            await syncConversation(convId, undefined, { forceReattach: true });
          }
        }
      } catch {
        // Ignore transient status failures on focus
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        void recoverActiveView();
      }
    };
    const handleWindowResume = () => {
      if (document.visibilityState === "visible") {
        void recoverActiveView();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("focus", handleWindowResume);
    window.addEventListener("online", handleWindowResume);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("focus", handleWindowResume);
      window.removeEventListener("online", handleWindowResume);
    };
  }, [syncConversation, refreshConversationsAndSyncTitles]);

  // Clean up SSE stream abort and flush any pending debounced draft writes on unmount or tab unload
  useEffect(() => {
    window.addEventListener("beforeunload", flushDraftPersistence);
    return () => {
      window.removeEventListener("beforeunload", flushDraftPersistence);
      flushDraftPersistence();
      abortRef.current?.();
    };
  }, [flushDraftPersistence]);

  // Updates current input ref and per-conversation draft map without re-rendering ChatPage on intermediate keystrokes,
  // and debounces synchronous localStorage persistence by 300ms so the typing event loop remains unblocked.
  const handleInputChange = useCallback(
    (value: string) => {
      currentInputRef.current = value;
      const key = activeConvId ?? DRAFT_NEW_KEY;
      const hadDraft = Boolean(draftsRef.current[key]?.trim());
      const hasDraft = Boolean(value.trim());

      const updated: ChatDraftMap = { ...draftsRef.current };
      if (hasDraft) {
        updated[key] = value;
      } else {
        delete updated[key];
      }
      draftsRef.current = updated;

      // Only trigger a React state update for `drafts` when the boolean presence of a draft flips (empty <-> non-empty),
      // so ChatSidebar's "Draft" badge appears/disappears on the first/last character without re-rendering on every character.
      if (hadDraft !== hasDraft) {
        setDrafts(updated);
      }

      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
      }
      draftPersistTimerRef.current = setTimeout(() => {
        draftPersistTimerRef.current = null;
        persistDrafts(draftsRef.current);
      }, 300);
    },
    [activeConvId]
  );

  // Switches the active conversation thread, preserving the outgoing thread's draft and restoring the incoming thread's draft
  const handleSelectConversation = useCallback(
    (newConvId: string) => {
      if (newConvId === activeConvId) return;

      // Cleanly detach local SSE stream listener (backend run keeps executing so returning re-attaches)
      if (abortRef.current) {
        abortRef.current();
        abortRef.current = null;
      }
      setLoading(false);
      setLiveTrace([]);
      liveTraceRef.current = [];
      setActiveRunModel(null);
      activeStreamConvIdRef.current = null;

      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
        draftPersistTimerRef.current = null;
      }

      // 1. Commit outgoing conversation's draft (or _new if switching away from an unpersisted thread)
      const currentKey = activeConvId ?? DRAFT_NEW_KEY;
      const currentText = currentInputRef.current;
      const updated: ChatDraftMap = { ...draftsRef.current };
      if (currentText.trim()) {
        updated[currentKey] = currentText;
      } else {
        delete updated[currentKey];
      }
      draftsRef.current = updated;
      setDrafts(updated);
      persistDrafts(updated);

      // 2. Load the target conversation's draft (or blank if none exists)
      const nextDraft = updated[newConvId] ?? "";
      setProgrammaticInput(nextDraft);
      setPendingImages([]);

      // 3. Switch active thread, restore its remembered model selector, and sync sidebar tab if switching across Active/Archived
      userOverrodeModelRef.current = false;
      const activeTarget = conversationsRef.current.find((c) => c.id === newConvId);
      const archivedTarget = activeTarget
        ? undefined
        : archivedConversationsRef.current.find((c) => c.id === newConvId);
      const targetConv = activeTarget ?? archivedTarget;
      if (targetConv) {
        if (archivedTarget) {
          sidebarViewRef.current = "archived";
          setSidebarView("archived");
        } else {
          sidebarViewRef.current = "active";
          setSidebarView("active");
        }
        applyConversationModel(
          { name: targetConv.last_model_name, tier: targetConv.last_model_tier },
          modelOptionsRef.current
        );
      }
      activeConvIdRef.current = newConvId;
      setActiveConvId(newConvId);
      try {
        localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, newConvId);
      } catch {
        // Ignore storage errors in restricted browser contexts
      }
      inputRef.current?.focus();
    },
    [activeConvId, setProgrammaticInput, applyConversationModel]
  );

  // Starts a fresh blank conversation thread, preserving the outgoing thread's draft and restoring the new chat draft (if any)
  const handleNewChat = useCallback(
    () => {
      if (activeConvId === null) {
        // Already viewing the new chat composer
        inputRef.current?.focus();
        return;
      }

      // Cleanly detach local SSE stream listener if opening a new chat while a turn was streaming
      if (abortRef.current) {
        abortRef.current();
        abortRef.current = null;
      }
      setLoading(false);
      setLiveTrace([]);
      liveTraceRef.current = [];
      setActiveRunModel(null);
      activeStreamConvIdRef.current = null;

      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
        draftPersistTimerRef.current = null;
      }

      // 1. Commit outgoing conversation's draft
      const currentKey = activeConvId;
      const currentText = currentInputRef.current;
      const updated: ChatDraftMap = { ...draftsRef.current };
      if (currentText.trim()) {
        updated[currentKey] = currentText;
      } else {
        delete updated[currentKey];
      }
      draftsRef.current = updated;
      setDrafts(updated);
      persistDrafts(updated);

      // 2. Restore new chat draft (or blank if none exists)
      const nextDraft = updated[DRAFT_NEW_KEY] ?? "";
      setProgrammaticInput(nextDraft);
      setPendingImages([]);

      // 3. Reset active thread to null, clear any armed 1× Boost back to baseline, and persist new chat indicator
      userOverrodeModelRef.current = false;
      if (singleTurnBoostRef.current) {
        singleTurnBoostRef.current = false;
        setSingleTurnBoost(false);
        selectedModelTierRef.current = baselineModelIdRef.current;
        setSelectedModelTier(baselineModelIdRef.current);
      }
      activeConvIdRef.current = null;
      setActiveConvId(null);
      setMessages([]);
      try {
        localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, "__new__");
      } catch {
        // Ignore storage errors in restricted browser contexts
      }
      inputRef.current?.focus();
    },
    [activeConvId, setProgrammaticInput]
  );

  const handleDeleteChat = useCallback(
    async (id: string, e?: React.MouseEvent) => {
      e?.stopPropagation();
      // Record deletion immediately before async network round-trips so concurrent sync/auto-title polls ignore this ID
      deletedConvIdsRef.current.add(id);

      // Cleanly abort in-flight SSE stream if deleting the active streaming thread
      if (activeStreamConvIdRef.current === id) {
        if (abortRef.current) {
          abortRef.current();
          abortRef.current = null;
        }
        setLoading(false);
        setLiveTrace([]);
        liveTraceRef.current = [];
        setActiveRunModel(null);
        activeStreamConvIdRef.current = null;
      }
      setActiveRunIds((prev) => prev.filter((cid) => cid !== id));

      await deleteConversation(id);
      const remainingActive = conversationsRef.current.filter(
        (c) => c.id !== id && !deletedConvIdsRef.current.has(c.id)
      );
      const remainingArchived = archivedConversationsRef.current.filter(
        (c) => c.id !== id && !deletedConvIdsRef.current.has(c.id)
      );
      conversationsRef.current = remainingActive;
      setConversations(remainingActive);
      archivedConversationsRef.current = remainingArchived;
      setArchivedConversations(remainingArchived);

      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
        draftPersistTimerRef.current = null;
      }

      // Prune the deleted conversation's draft from the map
      const updatedDrafts: ChatDraftMap = { ...draftsRef.current };
      delete updatedDrafts[id];
      draftsRef.current = updatedDrafts;
      setDrafts(updatedDrafts);
      persistDrafts(updatedDrafts);

      if (activeConvId === id) {
        const pool =
          sidebarViewRef.current === "archived"
            ? remainingArchived.length > 0
              ? remainingArchived
              : remainingActive
            : remainingActive;
        const nextConv = pool.length > 0 ? pool[0] : null;
        const nextId = nextConv ? nextConv.id : null;
        userOverrodeModelRef.current = false;
        if (nextConv) {
          applyConversationModel(
            { name: nextConv.last_model_name, tier: nextConv.last_model_tier },
            modelOptionsRef.current
          );
        }
        activeConvIdRef.current = nextId;
        setActiveConvId(nextId);
        const nextDraft = (nextId ? updatedDrafts[nextId] : updatedDrafts[DRAFT_NEW_KEY]) ?? "";
        setProgrammaticInput(nextDraft);
        try {
          if (nextId) {
            localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, nextId);
          } else {
            localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, "__new__");
          }
        } catch {
          // Ignore storage errors
        }
      }
    },
    [activeConvId, setProgrammaticInput, applyConversationModel]
  );

  // Soft-archives a conversation thread, preserving all messages/telemetry/drafts while segregating it from Active
  const handleArchiveChat = useCallback(
    async (id: string) => {
      if (activeRunIdsRef.current.includes(id)) return;
      try {
        const res = await archiveConversation(id);
        const target =
          conversationsRef.current.find((c) => c.id === id) ??
          archivedConversationsRef.current.find((c) => c.id === id);
        const archivedRecord: Conversation | null = target
          ? { ...target, archived_at: res.archived_at }
          : null;

        const nextActive = conversationsRef.current.filter((c) => c.id !== id);
        conversationsRef.current = nextActive;
        setConversations(nextActive);

        if (archivedRecord) {
          const nextArchived = [
            archivedRecord,
            ...archivedConversationsRef.current.filter((c) => c.id !== id),
          ];
          archivedConversationsRef.current = nextArchived;
          setArchivedConversations(nextArchived);
        }

        if (activeConvIdRef.current === id && sidebarViewRef.current === "active") {
          const nextConv = nextActive.length > 0 ? nextActive[0] : null;
          const nextId = nextConv ? nextConv.id : null;
          userOverrodeModelRef.current = false;
          if (nextConv) {
            applyConversationModel(
              { name: nextConv.last_model_name, tier: nextConv.last_model_tier },
              modelOptionsRef.current
            );
          }
          activeConvIdRef.current = nextId;
          setActiveConvId(nextId);
          const nextDraft =
            (nextId ? draftsRef.current[nextId] : draftsRef.current[DRAFT_NEW_KEY]) ?? "";
          setProgrammaticInput(nextDraft);
          try {
            localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, nextId ?? "__new__");
          } catch {
            // Ignore storage errors
          }
        }
      } catch (err) {
        console.error("Failed to archive conversation:", err);
      }
    },
    [setProgrammaticInput, applyConversationModel]
  );

  // Restores a soft-archived conversation thread back to the Active sidebar list
  const handleUnarchiveChat = useCallback(async (id: string) => {
    try {
      await unarchiveConversation(id);
      const target =
        archivedConversationsRef.current.find((c) => c.id === id) ??
        conversationsRef.current.find((c) => c.id === id);
      const nextArchived = archivedConversationsRef.current.filter((c) => c.id !== id);
      archivedConversationsRef.current = nextArchived;
      setArchivedConversations(nextArchived);

      if (target) {
        const restored: Conversation = { ...target, archived_at: null };
        const nextActive = [restored, ...conversationsRef.current.filter((c) => c.id !== id)];
        conversationsRef.current = nextActive;
        setConversations(nextActive);
      }

      sidebarViewRef.current = "active";
      setSidebarView("active");
      activeConvIdRef.current = id;
      setActiveConvId(id);
      try {
        localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, id);
      } catch {
        // Ignore storage errors
      }
    } catch (err) {
      console.error("Failed to unarchive conversation:", err);
    }
  }, []);

  // Updates the display title for a conversation in SQLite chats.db and synchronizes local UI state
  // - convId: UUID string identifying the target conversation row
  // - newTitle: trimmed new title string to persist
  const handleUpdateTitle = useCallback(async (convId: string, newTitle: string) => {
    const trimmed = newTitle.trim();
    if (!trimmed) return;
    // Optimistically update conversation title and mark as manual so background auto-titling cannot clobber it
    setConversations((prev) =>
      prev.map((c) => (c.id === convId ? { ...c, title: trimmed, title_source: "manual" } : c))
    );
    setArchivedConversations((prev) =>
      prev.map((c) => (c.id === convId ? { ...c, title: trimmed, title_source: "manual" } : c))
    );
    try {
      await updateConversationTitle(convId, trimmed);
    } catch (err) {
      handleTitleMutationError(convId, err, "Failed to update conversation title:", true);
    }
  }, [handleTitleMutationError]);

  // Invokes fast AI auto-titling for an existing conversation using the low-tier Flash/Sonnet model (force=true overrides manual/existing titles)
  const handleAutoGenerateTitle = useCallback(async (convId: string) => {
    try {
      const res = await autoGenerateConversationTitle(convId, true);
      if (res.title && !deletedConvIdsRef.current.has(convId)) {
        setConversations((prev) =>
          prev.map((c) => (c.id === convId ? { ...c, title: res.title!, title_source: "auto" } : c))
        );
        setArchivedConversations((prev) =>
          prev.map((c) => (c.id === convId ? { ...c, title: res.title!, title_source: "auto" } : c))
        );
      }
    } catch (err) {
      handleTitleMutationError(convId, err, "Failed to auto-generate conversation title:", false);
    }
  }, [handleTitleMutationError]);

  const handleSubmit = useCallback(
    async (e?: React.FormEvent) => {
      e?.preventDefault();
      const query = currentInputRef.current.trim();
      if ((!query && pendingImages.length === 0) || loading) return;

      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
        draftPersistTimerRef.current = null;
      }

      // Snapshot and clear staged image attachments
      const imagesToSend = [...pendingImages];
      setPendingImages([]);

      const turnModelOption =
        modelOptions.find((m) => m.id === selectedModelTier) ?? modelOptions[0];
      const turnTier = turnModelOption?.tier ?? selectedModelTier;
      const turnModelName = turnModelOption?.model_name ?? null;
      const isBoostedTurn = singleTurnBoostRef.current && isHighCostTier(turnTier);
      const revertOpt = isBoostedTurn
        ? resolveBoostRevertOption(modelOptions, turnModelOption, baselineModelIdRef.current)
        : undefined;
      const revertTargetId = revertOpt?.id ?? baselineModelIdRef.current;
      const persistedTier = isBoostedTurn ? (revertOpt?.tier ?? "medium") : turnTier;
      const persistedModelName = isBoostedTurn ? (revertOpt?.model_name ?? null) : turnModelName;
      // Clear manual-override guard now that the selected model is being committed to this turn
      userOverrodeModelRef.current = false;

      let targetConvId = activeConvId;
      let isNewConv = false;
      if (!targetConvId) {
        // Create new conversation on first message and seed its remembered baseline model metadata
        isNewConv = true;
        const initialTitleText = query || "Image Analysis";
        const title = initialTitleText.slice(0, 30) + (initialTitleText.length > 30 ? "..." : "");
        const res = await createConversation(title, {
          tier: persistedTier,
          name: persistedModelName,
        });
        targetConvId = res.conversation_id;
        // Mark active stream thread BEFORE updating activeConvId so useEffect([activeConvId]) doesn't clobber live state
        activeStreamConvIdRef.current = targetConvId;
        activeConvIdRef.current = targetConvId;
        setActiveConvId(targetConvId);
        try {
          localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, targetConvId);
        } catch {
          // Ignore storage errors
        }
        // Refresh conversations list to show the new one
        getConversations().then((list) => {
          conversationsRef.current = list;
          setConversations(list);
        });
      } else {
        activeStreamConvIdRef.current = targetConvId;
        // Optimistically bump `last_updated`, record remembered model (unless 1× Boost),
        // auto-unarchive if the user replied inside an archived thread, and move it to index 0
        const bumpedIso = new Date().toISOString();
        const archivedSource = archivedConversationsRef.current.find((c) => c.id === targetConvId);
        if (archivedSource) {
          const nextArchived = archivedConversationsRef.current.filter((c) => c.id !== targetConvId);
          archivedConversationsRef.current = nextArchived;
          setArchivedConversations(nextArchived);

          const restoredConv: Conversation = {
            ...archivedSource,
            archived_at: null,
            last_updated: bumpedIso,
            ...(isBoostedTurn
              ? {}
              : { last_model_tier: turnTier, last_model_name: turnModelName }),
          };
          const nextActive = [
            restoredConv,
            ...conversationsRef.current.filter((c) => c.id !== targetConvId),
          ];
          conversationsRef.current = nextActive;
          setConversations(nextActive);
          sidebarViewRef.current = "active";
          setSidebarView("active");
        } else {
          setConversations((prev) => {
            const target = prev.find((c) => c.id === targetConvId);
            if (!target) return prev;
            const next = [
              {
                ...target,
                last_updated: bumpedIso,
                ...(isBoostedTurn
                  ? {}
                  : { last_model_tier: turnTier, last_model_name: turnModelName }),
              },
              ...prev.filter((c) => c.id !== targetConvId),
            ];
            conversationsRef.current = next;
            return next;
          });
        }
      }

      const expectedReplyMinLength = messagesRef.current.length + 2;
      const userMsg: Message = {
        role: "user",
        content: query,
        images: imagesToSend.length > 0 ? imagesToSend : undefined,
        timestamp: new Date(),
        modelTier: turnTier,
        modelName: turnModelName,
      };
      setMessages((prev) => [...prev, userMsg]);
      setProgrammaticInput("");
      // Clear the submitted draft for this thread (and DRAFT_NEW_KEY if this initiated a fresh thread)
      const updatedDrafts: ChatDraftMap = { ...draftsRef.current };
      if (isNewConv) {
        delete updatedDrafts[DRAFT_NEW_KEY];
      }
      if (targetConvId) {
        delete updatedDrafts[targetConvId];
      }
      draftsRef.current = updatedDrafts;
      setDrafts(updatedDrafts);
      persistDrafts(updatedDrafts);
      if (lastCompletedTurnRef.current?.convId === targetConvId) {
        lastCompletedTurnRef.current = null;
      }
      delete missingRunSinceRef.current[targetConvId];
      lastSseActivityAtRef.current = Date.now();
      setActiveRunModel({
        tier: turnModelOption?.tier ?? selectedModelTier,
        name: turnModelOption?.model_name ?? null,
        label: turnModelOption?.label ?? selectedModelTier,
      });
      setActiveRunIds((prev) => (prev.includes(targetConvId) ? prev : [...prev, targetConvId]));
      setLoading(true);
      setLiveTrace([]);
      liveTraceRef.current = [];

      const abort = askBrainStream(
        query || "Analyze the attached image(s).",
        targetConvId,
        createStreamCallbacks(targetConvId, {
          fallbackModelTier: turnModelOption?.tier ?? selectedModelTier,
          fallbackModelName: turnModelOption?.model_name ?? null,
          minReplyHistoryLength: expectedReplyMinLength,
          persistModelSelection: isBoostedTurn ? false : true,
        }),
        selectedModelTier,
        imagesToSend.length > 0 ? imagesToSend : undefined,
        isBoostedTurn ? false : true
      );

      abortRef.current = abort;

      // Immediately snap the composer selector back to the baseline model once the 1× Boost turn has been dispatched
      if (isBoostedTurn) {
        singleTurnBoostRef.current = false;
        setSingleTurnBoost(false);
        selectedModelTierRef.current = revertTargetId;
        setSelectedModelTier(revertTargetId);
      }
    },
    [loading, activeConvId, selectedModelTier, modelOptions, pendingImages, createStreamCallbacks, setProgrammaticInput]
  );

  // handleStopAndRevert: aborts active stream, halts backend graph execution, purges unapproved HITL mutations,
  // rolls back LangGraph memory and chats.db, and restores the user prompt text + attachments to the composer
  const handleStopAndRevert = useCallback(async () => {
    if (!activeConvId) return;

    // 1. Immediately terminate client SSE stream fetch connection
    if (abortRef.current) {
      abortRef.current();
      abortRef.current = null;
    }

    delete missingRunSinceRef.current[activeConvId];
    setLoading(false);
    setLiveTrace([]);
    liveTraceRef.current = [];
    setActiveRunModel(null);
    activeStreamConvIdRef.current = null;
    setActiveRunIds((prev) => prev.filter((id) => id !== activeConvId));

    try {
      // 2. Halt backend execution thread, cancel pending HITL mutations, rollback checkpoints & chats.db
      const res = await stopAndRevertTurn(activeConvId);

      // 3. Restore query into composer and textarea focus so user does not lose input
      if (res.restored_query) {
        setProgrammaticInput(res.restored_query);
      }
      if (res.restored_images && res.restored_images.length > 0) {
        setPendingImages(res.restored_images);
      }

      // 4. Fetch updated ground-truth message history from database
      const history = await getChatHistory(activeConvId);
      setMessages(mapHistoryEntriesToMessages(history));

      // 5. Refresh conversations list and external capture cache count
      void reloadVisibleConversations();
      void refreshConversationCaptures(activeConvId);
    } catch (err) {
      console.error("Failed to stop and revert turn:", err);
    } finally {
      inputRef.current?.focus();
    }
  }, [activeConvId, setProgrammaticInput, refreshConversationCaptures, reloadVisibleConversations]);

  // handleToggleSidebarCollapse: memoized handler to toggle left conversation history menu and persist choice
  const handleToggleSidebarCollapse = useCallback((collapsed: boolean) => {
    setIsSidebarCollapsed(collapsed);
    try {
      localStorage.setItem(CHAT_SIDEBAR_COLLAPSED_KEY, String(collapsed));
    } catch {
      // Ignore quota/privacy errors in restricted browser contexts
    }
  }, []);

  // handleToggleInputCollapse: memoized handler to toggle bottom message input bar between full composer and compact rail
  const handleToggleInputCollapse = useCallback((collapsed?: boolean) => {
    setIsInputCollapsed((prev) => {
      const next = typeof collapsed === "boolean" ? collapsed : !prev;
      try {
        localStorage.setItem(CHAT_INPUT_COLLAPSED_KEY, String(next));
      } catch {
        // Ignore quota/privacy errors in restricted browser contexts
      }
      // If expanding, focus the input textarea on the next microtask so the user can type immediately
      if (!next) {
        queueMicrotask(() => {
          inputRef.current?.focus();
        });
      }
      return next;
    });
  }, []);

  // handleSelectPromptSuggestion: populates chat input, updates per-thread draft map, auto-expands composer, and focuses textarea
  const handleSelectPromptSuggestion = useCallback(
    (suggestion: string) => {
      if (draftPersistTimerRef.current) {
        clearTimeout(draftPersistTimerRef.current);
        draftPersistTimerRef.current = null;
      }
      setProgrammaticInput(suggestion);
      const key = activeConvId ?? DRAFT_NEW_KEY;
      const updated: ChatDraftMap = { ...draftsRef.current };
      if (suggestion.trim()) {
        updated[key] = suggestion;
      } else {
        delete updated[key];
      }
      draftsRef.current = updated;
      setDrafts(updated);
      persistDrafts(updated);
      setIsInputCollapsed(false);
      try {
        localStorage.setItem(CHAT_INPUT_COLLAPSED_KEY, "false");
      } catch {
        // Ignore quota errors in restricted browser contexts
      }
      queueMicrotask(() => {
        inputRef.current?.focus();
      });
    },
    [activeConvId, setProgrammaticInput]
  );

  // Global keyboard shortcuts:
  // - Escape while streaming: stops active agent execution and reverts the turn immediately
  // - '/' while viewing thread: expands the message bar and focuses the input
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      // Yield Escape and '/' to the open ConversationCacheModal so Escape never triggers Stop & Revert mid-stream
      if (isCacheModalOpen) {
        return;
      }

      // Esc shortcut: stops and reverts active streaming turn immediately
      if (loading && e.key === "Escape") {
        e.preventDefault();
        handleStopAndRevert();
        return;
      }

      const activeElement = document.activeElement;
      const isEditing =
        activeElement instanceof HTMLInputElement ||
        activeElement instanceof HTMLTextAreaElement ||
        activeElement?.getAttribute("contenteditable") === "true";
      if (!isEditing && e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        setIsInputCollapsed(false);
        try {
          localStorage.setItem(CHAT_INPUT_COLLAPSED_KEY, "false");
        } catch {
          // Ignore quota errors
        }
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", handleGlobalKeyDown);
    return () => window.removeEventListener("keydown", handleGlobalKeyDown);
  }, [loading, handleStopAndRevert, isCacheModalOpen]);

  // Opens the read-only Cache modal and refreshes the active conversation's capture metadata
  const handleOpenCacheModal = useCallback(() => {
    if (!activeConvId) return;
    setIsCacheModalOpen(true);
    void refreshConversationCaptures(activeConvId);
  }, [activeConvId, refreshConversationCaptures]);

  const handleCloseCacheModal = useCallback(() => {
    setIsCacheModalOpen(false);
  }, []);

  const handleRefreshCacheModal = useCallback(() => {
    if (!activeConvId) return;
    void refreshConversationCaptures(activeConvId);
  }, [activeConvId, refreshConversationCaptures]);

  const handleRefreshConversations = useCallback(async () => {
    return reloadVisibleConversations();
  }, [reloadVisibleConversations]);

  const {
    activeConversation: activeConv,
    parentConversation,
    childBranchesForActive,
    childBranchesByMessageId,
    branchingMessageIndex,
    isMergingBranch,
    handleBranchFromMessage,
    handleMergeBranchToParent,
  } = useChatBranching({
    conversations: allConversations,
    activeConvId,
    selectedModelTier,
    onRefreshConversations: handleRefreshConversations,
    onSelectConversation: handleSelectConversation,
  });

  const activeModelOption =
    modelOptions.find((m) => m.id === selectedModelTier) ?? modelOptions[0];
  const activeModelLabel = activeModelOption?.label ?? selectedModelTier;
  const revertBoostOption = resolveBoostRevertOption(
    modelOptions,
    activeModelOption,
    baselineModelId
  );
  const revertModelLabel = revertBoostOption?.short_label ?? revertBoostOption?.label ?? "Medium";
  // Use the running turn's model metadata in the live Thinking Panel banner so switching threads preserves accuracy
  // Resolves concrete model name before tier ID so e.g. Claude Haiku 5.5 (`tier: "low"`) never matches Gemini's `id: "low"` entry
  const liveStatusModelLabel = useMemo(
    () => resolveLiveModelLabel(activeRunModel, modelOptions, activeModelLabel),
    [activeRunModel, modelOptions, activeModelLabel]
  );

  return (
    <div className="flex h-[calc(100dvh-4rem)] md:h-full md:max-h-screen relative overflow-hidden">
      {/* ── Collapsible Conversation History Sidebar Menu ──── */}
      <ChatSidebar
        conversations={conversations}
        archivedConversations={archivedConversations}
        activeConvId={activeConvId}
        isCollapsed={isSidebarCollapsed}
        isMobileOpen={isMobileSidebarOpen}
        modelOptions={modelOptions}
        selectedModelTier={selectedModelTier}
        drafts={drafts}
        activeRunConvIds={activeRunIds}
        sidebarView={sidebarView}
        onChangeSidebarView={setSidebarView}
        onToggleCollapse={handleToggleSidebarCollapse}
        onCloseMobile={() => setIsMobileSidebarOpen(false)}
        onSelectConversation={handleSelectConversation}
        onSelectModelTier={handleSelectModelTier}
        onNewChat={handleNewChat}
        onArchiveConversation={handleArchiveChat}
        onUnarchiveConversation={handleUnarchiveChat}
        onDeleteConversation={handleDeleteChat}
      />

      {/* ── Main Chat Area ──────────────────────────────────── */}
      <div className="flex flex-col flex-1 min-w-0">
        <ChatHeader
          title={activeConv?.title}
          activeConvId={activeConvId}
          isArchived={Boolean(activeConv?.archived_at)}
          isRunning={Boolean(activeConvId && activeRunIds.includes(activeConvId))}
          onOpenMobileSidebar={() => setIsMobileSidebarOpen(true)}
          onUpdateTitle={handleUpdateTitle}
          onAutoGenerateTitle={handleAutoGenerateTitle}
          onArchiveChat={handleArchiveChat}
          onUnarchiveChat={handleUnarchiveChat}
          onDeleteChat={handleDeleteChat}
          cacheCount={cacheCaptures.length}
          onOpenCache={handleOpenCacheModal}
        />

        <BranchLineageBar
          activeConversation={activeConv}
          parentConversation={parentConversation}
          childBranches={childBranchesForActive}
          isMerging={isMergingBranch}
          onSelectConversation={handleSelectConversation}
          onMergeToParent={handleMergeBranchToParent}
        />

        <ChatMessageThread
          activeConvId={activeConvId}
          messages={messages}
          loading={loading}
          liveTrace={liveTrace}
          activeModelLabel={liveStatusModelLabel}
          childBranchesByMessageId={childBranchesByMessageId}
          branchingMessageIndex={branchingMessageIndex}
          onSelectPromptSuggestion={handleSelectPromptSuggestion}
          onStopAndRevert={handleStopAndRevert}
          onRevertLastTurn={handleStopAndRevert}
          onBranchMessage={handleBranchFromMessage}
          onSelectConversation={handleSelectConversation}
        />

        {activeConv?.archived_at && (
          <div className="px-4 md:px-8 py-2 border-t border-amber-500/25 bg-amber-500/10 flex items-center justify-between gap-3 flex-wrap shrink-0">
            <div className="flex items-center gap-2 text-xs text-amber-200 min-w-0">
              <span className="px-2 py-0.5 rounded-full text-[0.65rem] font-mono font-semibold bg-amber-500/20 border border-amber-500/35 text-amber-300 shrink-0">
                Archived
              </span>
              <span className="truncate text-amber-100/80">
                Archived on{" "}
                {new Date(activeConv.archived_at).toLocaleDateString(undefined, {
                  month: "short",
                  day: "numeric",
                  year: "numeric",
                })}
                . Send a message below to automatically unarchive and continue.
              </span>
            </div>
            <button
              type="button"
              onClick={() => void handleUnarchiveChat(activeConv.id)}
              className="px-2.5 py-1 rounded-lg text-xs font-medium bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-200 transition-colors shrink-0 cursor-pointer"
            >
              Unarchive
            </button>
          </div>
        )}

        <ChatInputBar
          input={input}
          inputSyncId={inputSyncId}
          loading={loading}
          isCollapsed={isInputCollapsed}
          modelOptions={modelOptions}
          selectedModelTier={selectedModelTier}
          activeModelLabel={activeModelLabel}
          singleTurnBoost={singleTurnBoost}
          revertModelLabel={revertModelLabel}
          onToggleSingleTurnBoost={handleToggleSingleTurnBoost}
          inputRef={inputRef}
          pendingImages={pendingImages}
          onAddImages={handleAddImages}
          onRemoveImage={handleRemoveImage}
          onChangeInput={handleInputChange}
          onSelectModelTier={handleSelectModelTier}
          onToggleCollapse={handleToggleInputCollapse}
          onStopAndRevert={handleStopAndRevert}
          onSubmit={handleSubmit}
        />
      </div>

      {/* ── Read-Only Per-Conversation Capture Cache Modal ───── */}
      {isCacheModalOpen && activeConvId && (
        <ConversationCacheModal
          key={activeConvId}
          conversationId={activeConvId}
          conversationTitle={activeConv?.title}
          captures={cacheCaptures}
          isRefreshingList={isCacheLoading}
          onRefreshList={handleRefreshCacheModal}
          onClose={handleCloseCacheModal}
        />
      )}
    </div>
  );
}

