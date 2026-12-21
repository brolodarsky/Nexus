"use client";

/**
 * page.tsx — Brain Explorer & Vault Knowledge Browser.
 *
 * Provides a master-detail file browser for the entire Obsidian Vault:
 * - Left rail: Collapsible directory hierarchy with folder navigation.
 * - Right pane: Full document reader featuring auto-collapsed YAML frontmatter metadata,
 *   rich Markdown rendering (GFM tables, checkboxes, Obsidian callouts, and [[Wiki-Links]]),
 *   reading metrics, raw/preview view modes, and one-click copy.
 */

import React, { useEffect, useState, useMemo, useCallback, useRef } from "react";
import { VaultEntry, listVault, getNote } from "@/lib/api";
import MarkdownMessage from "@/components/MarkdownMessage";
import NoteFrontmatter, { splitNoteFrontmatter } from "@/components/NoteFrontmatter";
import ColumnResizeHandle, { useResizableColumn } from "@/components/ColumnResizeHandle";
import { NoteLineNumberToggle, useNoteLineNumbers } from "@/components/NoteLineNumberToggle";
import RawNoteViewer from "@/components/RawNoteViewer";
import { SpeakButton } from "@/components/tts";

// normalizeNoteTarget: Strips optional `#heading` anchors, normalizes Windows backslashes,
// and drops any redundant leading `Vault/` prefix so wikilinks and HITL paths resolve uniformly.
function normalizeNoteTarget(rawTarget: string): string {
  return rawTarget
    .split("#")[0]
    .trim()
    .replace(/\\/g, "/")
    .replace(/^Vault\//i, "");
}

// ParsedVaultNotePath: Structured breakdown returned by `parseCanonicalNotePath` for syncing
// both the active note badge/breadcrumbs and the left sidebar's directory path.
interface ParsedVaultNotePath {
  canonicalPath: string; // Full Vault-relative POSIX path (e.g. "3. Operations/Note.md")
  name: string;          // Terminal filename including extension (e.g. "Note.md")
  folder: string;        // Parent Vault-relative folder, or "" when the note lives at Vault root
}

// parseCanonicalNotePath: Splits a canonical Vault-relative path into filename and parent folder.
function parseCanonicalNotePath(rawPath: string): ParsedVaultNotePath {
  const canonicalPath = normalizeNoteTarget(rawPath);
  const parts = canonicalPath.split("/").filter(Boolean);
  const rawName = parts[parts.length - 1] || canonicalPath;
  const name = rawName.includes(".") ? rawName : `${rawName}.md`;
  const folder = parts.length > 1 ? parts.slice(0, -1).join("/") : "";
  return { canonicalPath, name, folder };
}

// syncBrowserNoteParam: Updates `?note=` in the browser URL via History API (`pushState` adds a
// back-button entry; `replaceState` upgrades bare wikilink query params in-place without duplicates).
function syncBrowserNoteParam(notePath: string, mode: "push" | "replace"): void {
  try {
    const url = new URL(window.location.href);
    if (mode === "push" && url.searchParams.get("note") === notePath) {
      return;
    }
    url.searchParams.set("note", notePath);
    if (mode === "replace") {
      window.history.replaceState(null, "", url.toString());
    } else {
      window.history.pushState(null, "", url.toString());
    }
  } catch {
    // Ignore History API errors in restricted or sandboxed browser contexts
  }
}

export default function BrainExplorerPage() {
  // currentPath: relative directory path from Vault root (e.g. "1. Core/1.1. Philosophy & Personal North Star")
  const [currentPath, setCurrentPath] = useState<string>("");
  // entries: directory items (files and subfolders) in the active directory
  const [entries, setEntries] = useState<VaultEntry[]>([]);
  // loadingList: visual pulse indicator when fetching directory entries
  const [loadingList, setLoadingList] = useState(true);

  // selectedNote: metadata for the currently active note
  const [selectedNote, setSelectedNote] = useState<VaultEntry | null>(null);
  // noteContent: raw UTF-8 content fetched from /api/vault/note
  const [noteContent, setNoteContent] = useState<string>("");
  // loadingNote: visual pulse indicator while loading note content
  const [loadingNote, setLoadingNote] = useState(false);

  // viewMode: toggles between rendered rich markdown ("preview") and raw source ("raw")
  const [viewMode, setViewMode] = useState<"preview" | "raw">("preview");
  // showLineNumbers: persistent toggle for source-line gutters in both Preview and Raw note views
  const { showLineNumbers, toggleLineNumbers } = useNoteLineNumbers();

  // expandedNotePath: path of the note whose frontmatter is currently expanded (defaults to null = auto-collapsed)
  // By tracking the path of the expanded note, switching notes automatically renders the new note collapsed
  const [expandedNotePath, setExpandedNotePath] = useState<string | null>(null);
  const isFrontmatterExpanded = selectedNote ? expandedNotePath === selectedNote.path : false;
  const toggleFrontmatter = useCallback(() => {
    if (!selectedNote) return;
    setExpandedNotePath((prev) => (prev === selectedNote.path ? null : selectedNote.path));
  }, [selectedNote]);

  // isNoteCopied: temporary 2-second checkmark feedback when copying note content to clipboard
  const [isNoteCopied, setIsNoteCopied] = useState(false);

  // isExplorerCollapsed: toggles the file tree menu between resizable drawer and a compact rail (w-14)
  const [isExplorerCollapsed, setIsExplorerCollapsed] = useState(false);
  // explorerResize: drag-resizable Brain Explorer sidebar width persisted in browser `localStorage` (`nexus_vault_sidebar_width`)
  const explorerResize = useResizableColumn({
    storageKey: "nexus_vault_sidebar_width",
    defaultWidth: 320,
    minWidth: 210,
    maxWidth: 620,
    minRemainingViewport: 320,
  });

  // pinnedNotes: array of note paths pinned to the Home page, synchronized via localStorage
  const [pinnedNotes, setPinnedNotes] = useState<string[]>([]);

  // Monotonic request ID refs prevent stale async responses (e.g. initial root directory list or
  // rapid wikilink clicks) from overwriting newer state once resolved out of order.
  const listRequestIdRef = useRef(0);
  const selectRequestIdRef = useRef(0);

  // Load pinned notes from localStorage on mount
  useEffect(() => {
    queueMicrotask(() => {
      try {
        const saved = localStorage.getItem("nexus_pinned_notes");
        if (saved) {
          const parsed = JSON.parse(saved);
          if (Array.isArray(parsed)) setPinnedNotes(parsed);
        }
      } catch {
        // Ignore localStorage access restrictions in sandboxed contexts
      }
    });
  }, []);

  // togglePinNote: Toggles whether the currently selected note is pinned to the Home page
  const togglePinNote = (path: string) => {
    const next = pinnedNotes.includes(path)
      ? pinnedNotes.filter((p) => p !== path)
      : [...pinnedNotes, path];
    setPinnedNotes(next);
    try {
      localStorage.setItem("nexus_pinned_notes", JSON.stringify(next));
    } catch {
      // Ignore quota/privacy errors
    }
  };

  // fetchDirectory: loads folder contents from /api/vault/list?path=... with stale-response protection
  const fetchDirectory = useCallback(async (path: string) => {
    const requestId = ++listRequestIdRef.current;
    setLoadingList(true);
    try {
      const data = await listVault(path);
      if (requestId !== listRequestIdRef.current) return;
      setEntries(data);
    } catch (e) {
      if (requestId !== listRequestIdRef.current) return;
      console.error("Failed to list vault directory:", e);
    } finally {
      if (requestId === listRequestIdRef.current) {
        setLoadingList(false);
      }
    }
  }, []);

  // handleSelectNote: loads note content from backend, resolves its canonical Vault path to sync
  // breadcrumbs and the left Explorer directory, resets frontmatter collapsed, and optionally updates URL history.
  const handleSelectNote = useCallback(
    async (
      entry: VaultEntry,
      options?: { syncUrl?: "push" | "replace" | "none" }
    ) => {
      const requestId = ++selectRequestIdRef.current;
      setSelectedNote(entry);
      setLoadingNote(true);

      try {
        const data = await getNote(entry.path);
        // Drop stale response if the user clicked another note before this fetch resolved
        if (requestId !== selectRequestIdRef.current) return;

        const { canonicalPath, name, folder } = parseCanonicalNotePath(
          data.path || entry.path
        );
        setSelectedNote({
          ...entry,
          name,
          path: canonicalPath,
          type: "file",
        });
        setCurrentPath(folder);
        setNoteContent(data.content);

        const syncUrl = options?.syncUrl ?? "none";
        if (syncUrl === "push" || syncUrl === "replace") {
          syncBrowserNoteParam(canonicalPath, syncUrl);
        }
      } catch {
        if (requestId !== selectRequestIdRef.current) return;
        setNoteContent("Error loading note.");
      } finally {
        if (requestId === selectRequestIdRef.current) {
          setLoadingNote(false);
        }
      }
    },
    []
  );

  // openNoteFromSearch: reads `?note=` from the current browser URL and loads that note.
  const openNoteFromSearch = useCallback(
    (syncUrl: "replace" | "none") => {
      try {
        const params = new URLSearchParams(window.location.search);
        const targetNote = params.get("note");
        if (!targetNote) return;

        const baseTarget = normalizeNoteTarget(targetNote);
        if (!baseTarget) return;

        const parts = baseTarget.split("/").filter(Boolean);
        if (parts.length > 1) {
          setCurrentPath(parts.slice(0, -1).join("/"));
        }
        const entryName = parts[parts.length - 1] || baseTarget;
        const cleanName = entryName.includes(".") ? entryName : `${entryName}.md`;
        const entry: VaultEntry = {
          name: cleanName,
          path: baseTarget,
          type: "file",
        };
        void handleSelectNote(entry, { syncUrl });
      } catch {
        // Ignore URL parsing errors
      }
    },
    [handleSelectNote]
  );

  // Inspect URL search params on mount to open linked notes and normalize bare wikilinks in-place,
  // and listen for browser Back/Forward (`popstate`) so navigating between viewed notes stays in sync.
  useEffect(() => {
    queueMicrotask(() => {
      openNoteFromSearch("replace");
    });

    const handlePopState = () => {
      openNoteFromSearch("none");
    };
    window.addEventListener("popstate", handlePopState);
    return () => {
      window.removeEventListener("popstate", handlePopState);
    };
  }, [openNoteFromSearch]);

  useEffect(() => {
    queueMicrotask(() => {
      void fetchDirectory(currentPath);
    });
  }, [currentPath, fetchDirectory]);

  // handleWikiLinkClick: in-place navigation when clicking an Obsidian [[Wiki-Link]] inside the note
  const handleWikiLinkClick = useCallback(
    (target: string) => {
      const baseTarget = normalizeNoteTarget(target);
      if (!baseTarget) return;

      const entryName = baseTarget.split("/").pop() || baseTarget;
      const cleanName = entryName.includes(".") ? entryName : `${entryName}.md`;
      const entry: VaultEntry = {
        name: cleanName,
        path: baseTarget,
        type: "file",
      };
      void handleSelectNote(entry, { syncUrl: "push" });
    },
    [handleSelectNote]
  );

  // handleNavigateToFolder: jumps the left Brain Explorer to a clicked breadcrumb folder and ensures it is expanded
  const handleNavigateToFolder = useCallback((folderPath: string) => {
    setCurrentPath(folderPath);
    setIsExplorerCollapsed(false);
  }, []);

  // handleCopyNoteContent: copies cleaned markdown body or full note to clipboard
  const handleCopyNoteContent = useCallback(() => {
    if (!noteContent) return;
    const clean = noteContent.replace(/^---\s*File:[^\n]*---\r?\n\r?\n?/i, "");
    navigator.clipboard.writeText(clean);
    setIsNoteCopied(true);
    setTimeout(() => setIsNoteCopied(false), 2000);
  }, [noteContent]);

  function handleNavigateUp() {
    const parts = currentPath.split("/").filter(Boolean);
    parts.pop();
    setCurrentPath(parts.join("/"));
  }

  function handleNavigateDown(folder: string) {
    const newPath = currentPath ? `${currentPath}/${folder}` : folder;
    setCurrentPath(newPath);
  }

  // ── Note Content Parsing & Separation ─────────────────────────────────────

  // Normalize note text (stripping any BOM or legacy tool wrappers) and extract YAML frontmatter + body start offset
  const { cleanContent, frontmatterRaw, markdownBody, bodyStartLine } = useMemo(
    () => splitNoteFrontmatter(noteContent || ""),
    [noteContent]
  );

  // Document metrics: word count, total source lines, and estimated reading time
  const wordCount = useMemo(() => {
    if (!markdownBody) return 0;
    return markdownBody.split(/\s+/).filter(Boolean).length;
  }, [markdownBody]);

  const lineCount = useMemo(() => {
    if (!cleanContent) return 0;
    return cleanContent.split(/\r?\n/).length;
  }, [cleanContent]);

  const readingTimeMinutes = Math.max(1, Math.ceil(wordCount / 225));

  // Path segments for breadcrumbs navigation
  const pathSegments = useMemo(() => {
    if (!selectedNote) return [];
    return selectedNote.path.split("/").filter(Boolean);
  }, [selectedNote]);

  return (
    <div className="flex flex-col md:flex-row min-h-[calc(100dvh-4rem)] md:h-[calc(100vh)] bg-bg-primary">
      {/* ── Left Sidebar (Explorer Menu) ────────────────────── */}
      {isExplorerCollapsed ? (
        // Collapsed Rail: Slim horizontal bar on mobile (< 768px) or vertical column (w-14) on desktop (`md:`)
        <aside
          className="w-full md:w-14 border-b md:border-b-0 md:border-r border-border-subtle flex flex-row md:flex-col bg-bg-secondary/40 py-2.5 px-3 md:py-4 md:px-0 items-center gap-2 md:gap-0 shrink-0 transition-all duration-300 ease-in-out select-none"
          aria-label="Collapsed Brain Explorer"
        >
          <button
            onClick={() => setIsExplorerCollapsed(false)}
            className="p-2 rounded-lg text-text-muted hover:text-accent-cyan hover:bg-bg-surface transition-colors flex items-center justify-center shrink-0 cursor-pointer"
            title="Expand Brain Explorer"
            aria-label="Expand Brain Explorer"
          >
            <svg className="w-4 h-4 rotate-90 md:rotate-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M13 5l7 7-7 7M5 5l7 7-7 7" />
            </svg>
          </button>

          <div
            onClick={() => setIsExplorerCollapsed(false)}
            className="md:mt-3 cursor-pointer p-1.5 md:p-2 rounded-xl text-accent-cyan hover:bg-bg-surface transition-colors flex flex-row md:flex-col items-center gap-1.5 md:gap-1"
            title="Brain Explorer — Click to expand"
          >
            <span className="text-xl">🗂️</span>
            <span className="text-xs font-medium md:hidden">Vault Explorer</span>
          </div>

          {selectedNote && (
            <div
              className="ml-auto md:ml-0 md:mt-auto md:mb-4 p-1.5 md:p-2 text-center truncate max-w-[50%] md:max-w-none"
              title={`Active Note: ${selectedNote.name}`}
            >
              <span className="text-base opacity-70">📄</span>
              <span className="text-xs text-text-muted ml-1 md:hidden truncate">{selectedNote.name}</span>
            </div>
          )}
        </aside>
      ) : (
        // Expanded Explorer Menu: Drag-resizable directory hierarchy (`nexus_vault_sidebar_width`), navigate up, and file list
        <aside
          style={explorerResize.panelStyle}
          className={`relative w-full md:w-[var(--panel-width)] max-h-[38vh] md:max-h-none border-b md:border-b-0 md:border-r border-border-subtle flex flex-col bg-bg-secondary/40 shrink-0 ${
            explorerResize.isResizing ? "select-none transition-none" : "transition-[width] duration-200 ease-in-out"
          }`}
          aria-label="Brain Explorer Menu"
        >
          <ColumnResizeHandle
            resize={explorerResize}
            minWidth={210}
            maxWidth={620}
            ariaLabel="Resize Brain Explorer sidebar"
          />
          <div className="p-4 border-b border-border-subtle shrink-0 flex items-center justify-between">
            <div className="overflow-hidden">
              <h2 className="font-semibold text-lg text-text-primary tracking-tight">Brain Explorer</h2>
              <div className="text-xs text-text-muted mt-1 font-mono truncate" title={currentPath ? `Vault/${currentPath}` : "Vault Root"}>
                {currentPath ? `Vault/${currentPath}` : "Vault Root"}
              </div>
            </div>
            {/* Collapse toggle button */}
            <button
              onClick={() => setIsExplorerCollapsed(true)}
              className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-surface transition-colors shrink-0 cursor-pointer"
              title="Collapse Explorer Menu"
              aria-label="Collapse Explorer Menu"
            >
              <svg className="w-4 h-4 rotate-90 md:rotate-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M11 19l-7-7 7-7m8 14l-7-7 7-7" />
              </svg>
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-2">
            {currentPath !== "" && (
              <button
                onClick={handleNavigateUp}
                className="w-full text-left px-3 py-2.5 rounded-lg hover:bg-bg-surface transition-colors flex items-center gap-3 text-sm font-medium text-text-secondary group cursor-pointer"
              >
                <span className="text-xl opacity-60 group-hover:opacity-100 transition-opacity">↵</span>
                <span>.. (Up one level)</span>
              </button>
            )}

            {loadingList ? (
              <div className="p-4 text-sm text-text-muted animate-pulse">Loading directory...</div>
            ) : entries.length === 0 ? (
              <div className="p-4 text-sm text-text-muted">Empty directory.</div>
            ) : (
              <ul className="space-y-1 mt-1">
                {entries.map((entry) => {
                  const isSelected = selectedNote?.path === entry.path;
                  if (entry.type === "directory") {
                    return (
                      <li key={entry.path}>
                        <button
                          onClick={() => handleNavigateDown(entry.name)}
                          className="w-full text-left px-3 py-2 rounded-lg hover:bg-bg-surface transition-colors flex items-center gap-3 text-sm text-text-primary cursor-pointer"
                        >
                          <span className="text-lg">📁</span>
                          <span className="truncate">{entry.name}</span>
                        </button>
                      </li>
                    );
                  } else {
                    return (
                      <li key={entry.path}>
                        <button
                          onClick={() => void handleSelectNote(entry, { syncUrl: "push" })}
                          className={`w-full text-left px-3 py-2 rounded-lg transition-all flex items-center gap-3 text-sm cursor-pointer ${
                            isSelected
                              ? "bg-accent-cyan/15 border border-accent-cyan/30 text-accent-cyan shadow-[0_0_10px_rgba(56,189,248,0.1)]"
                              : "hover:bg-bg-surface text-text-secondary hover:text-text-primary"
                          }`}
                        >
                          <span className="text-lg opacity-80">📄</span>
                          <span className="truncate flex-1">{entry.name.replace(/\.md$/, "")}</span>
                        </button>
                      </li>
                    );
                  }
                })}
              </ul>
            )}
          </div>
        </aside>
      )}

      {/* ── Right Content Area ───────────────────────────── */}
      <div className="flex-1 flex flex-col min-h-[55vh] md:h-full bg-bg-primary overflow-hidden">
        {!selectedNote ? (
          <div className="flex-1 flex flex-col items-center justify-center text-text-muted animate-fade-in-up p-6 text-center">
            <div className="text-6xl mb-4 opacity-50">🗂️</div>
            <p className="text-lg font-medium text-text-primary">No Note Selected</p>
            <p className="text-sm mt-2 max-w-sm text-text-secondary">
              Select a markdown file from the explorer to read its rendered contents.
            </p>
          </div>
        ) : (
          <>
            {/* ── Document Header & Action Bar ───────────────────── */}
            <div className="p-4 md:p-6 border-b border-border-subtle bg-bg-secondary/25 shrink-0 space-y-4">
              {/* Top Row: Title, Breadcrumbs, and Actions */}
              <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
                <div className="min-w-0">
                  {/* Breadcrumbs Navigation */}
                  <div className="flex items-center gap-1.5 text-xs text-text-muted font-mono mb-1.5 flex-wrap">
                    <button
                      type="button"
                      onClick={() => handleNavigateToFolder("")}
                      className="hover:text-accent-cyan hover:underline cursor-pointer transition-colors"
                      title="Open Vault Root in Brain Explorer"
                    >
                      Vault
                    </button>
                    {pathSegments.slice(0, -1).map((seg, idx) => {
                      const folderPath = pathSegments.slice(0, idx + 1).join("/");
                      return (
                        <React.Fragment key={folderPath}>
                          <span className="opacity-40">/</span>
                          <button
                            type="button"
                            onClick={() => handleNavigateToFolder(folderPath)}
                            className="text-text-secondary hover:text-accent-cyan hover:underline cursor-pointer transition-colors"
                            title={`Open Vault/${folderPath} in Brain Explorer`}
                          >
                            {seg}
                          </button>
                        </React.Fragment>
                      );
                    })}
                    <span className="opacity-40">/</span>
                    <span className="text-accent-cyan/80 font-medium">
                      {selectedNote.name}
                    </span>
                  </div>

                  {/* Document Title */}
                  <h1 className="text-2xl md:text-3xl font-bold tracking-tight text-text-primary truncate">
                    {selectedNote.name.replace(/\.md$/, "")}
                  </h1>
                </div>

                {/* Document Actions Bar */}
                <div className="flex items-center gap-2 flex-wrap shrink-0">
                  {/* View Mode Toggle: Preview (Formatted) vs Raw (Source) */}
                  <div className="flex items-center rounded-xl bg-bg-surface/80 border border-border-subtle p-0.5 text-xs">
                    <button
                      type="button"
                      onClick={() => setViewMode("preview")}
                      className={`px-2.5 py-1 rounded-lg font-medium transition-all cursor-pointer flex items-center gap-1.5 ${
                        viewMode === "preview"
                          ? "bg-accent-cyan/15 text-accent-cyan shadow-sm"
                          : "text-text-muted hover:text-text-primary"
                      }`}
                      title="Rendered Markdown view"
                    >
                      <span>👁️</span>
                      <span>Preview</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setViewMode("raw")}
                      className={`px-2.5 py-1 rounded-lg font-medium transition-all cursor-pointer flex items-center gap-1.5 ${
                        viewMode === "raw"
                          ? "bg-accent-cyan/15 text-accent-cyan shadow-sm"
                          : "text-text-muted hover:text-text-primary"
                      }`}
                      title="Raw Markdown source view"
                    >
                      <span>📝</span>
                      <span>Raw</span>
                    </button>
                  </div>

                  {/* Source Line Numbers Gutter Toggle (applies to both Preview and Raw views) */}
                  <NoteLineNumberToggle
                    showLineNumbers={showLineNumbers}
                    onToggle={toggleLineNumbers}
                  />

                  {/* Cloud TTS Read-Aloud Button */}
                  <SpeakButton
                    variant="button"
                    sourceId={`note:${selectedNote.path}`}
                    title={selectedNote.name.replace(/\.md$/, "")}
                    subtitle={currentPath || "Vault Root"}
                    sourceType="note"
                    rawText={cleanContent}
                    disabled={loadingNote || !markdownBody.trim()}
                  />

                  {/* Copy Markdown Button */}
                  <button
                    type="button"
                    onClick={handleCopyNoteContent}
                    className="px-3 py-1.5 rounded-xl border border-border-subtle bg-bg-surface hover:text-accent-cyan hover:border-accent-cyan/30 text-xs font-medium transition-all flex items-center gap-1.5 cursor-pointer"
                    title="Copy note markdown to clipboard"
                  >
                    {isNoteCopied ? (
                      <>
                        <span className="text-accent-emerald font-bold">✓</span>
                        <span className="text-accent-emerald font-medium">Copied!</span>
                      </>
                    ) : (
                      <>
                        <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                          <rect x="9" y="9" width="13" height="13" rx="2" />
                          <path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" />
                        </svg>
                        <span>Copy</span>
                      </>
                    )}
                  </button>

                  {/* Pin / Unpin Note to Home Page */}
                  <button
                    type="button"
                    onClick={() => togglePinNote(selectedNote.path)}
                    className={`px-3 py-1.5 rounded-xl text-xs font-semibold flex items-center gap-1.5 transition-all cursor-pointer ${
                      pinnedNotes.includes(selectedNote.path)
                        ? "bg-accent-amber/20 text-accent-amber border border-accent-amber/40 hover:bg-accent-rose/20 hover:text-accent-rose hover:border-accent-rose/40"
                        : "bg-accent-cyan/15 text-accent-cyan border border-accent-cyan/30 hover:bg-accent-cyan/25"
                    }`}
                    title={
                      pinnedNotes.includes(selectedNote.path)
                        ? "Unpin note from Home page"
                        : "Pin note to Home page"
                    }
                  >
                    <span>📌</span>
                    <span>
                      {pinnedNotes.includes(selectedNote.path) ? "Pinned" : "Pin Note"}
                    </span>
                  </button>
                </div>
              </div>

              {/* Sub-Header: Metrics & Path */}
              <div className="flex items-center justify-between gap-3 text-xs text-text-muted flex-wrap">
                <div className="flex items-center gap-3 font-mono text-[0.72rem]">
                  <span>{wordCount.toLocaleString()} words</span>
                  <span>•</span>
                  <span>{lineCount.toLocaleString()} lines</span>
                  <span>•</span>
                  <span>~{readingTimeMinutes} min read</span>
                </div>
              </div>
            </div>

            {/* ── Document Reader Surface ──────────────────────── */}
            <div className="flex-1 overflow-y-auto p-4 md:p-8 bg-bg-primary">
              {loadingNote ? (
                <div className="max-w-4xl mx-auto py-12 flex flex-col items-center justify-center text-text-muted gap-3">
                  <span className="w-6 h-6 border-2 border-accent-cyan/30 border-t-accent-cyan rounded-full animate-spin"></span>
                  <span className="text-xs font-mono">Reading note from Vault...</span>
                </div>
              ) : viewMode === "raw" ? (
                // Raw Markdown Source View with optional 1-based line-number gutter
                <RawNoteViewer
                  content={cleanContent}
                  showLineNumbers={showLineNumbers}
                />
              ) : (
                // Formatted Sexy Markdown Preview View
                <article className="max-w-4xl mx-auto w-full glass-card border border-border-subtle/60 rounded-2xl p-6 md:p-10 shadow-2xl bg-bg-card">
                  {/* Auto-Collapsing Frontmatter Panel */}
                  {frontmatterRaw && (
                    <div className="mb-6">
                      <NoteFrontmatter
                        rawYaml={frontmatterRaw}
                        isExpanded={isFrontmatterExpanded}
                        onToggleExpand={toggleFrontmatter}
                      />
                    </div>
                  )}

                  {/* Rendered Markdown Body */}
                  <div className="prose prose-invert max-w-none">
                    <MarkdownMessage
                      content={markdownBody || "_Note is empty._"}
                      onWikiLinkClick={handleWikiLinkClick}
                      showLineNumbers={showLineNumbers}
                      lineNumberOffset={bodyStartLine - 1}
                    />
                  </div>
                </article>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
