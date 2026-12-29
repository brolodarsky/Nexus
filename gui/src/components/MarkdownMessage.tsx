"use client";

// memo: Higher-order React wrapper that skips re-rendering when props (`content`) are shallowly equal
// useMemo: Caches the regex-preprocessed Markdown string between renders unless `content` changes
// useEffect: Registers the document-level list-copy listener while at least one MarkdownMessage is mounted
// useState, useRef, useCallback: Manage per-code-block clipboard copy state and cleanup timers
// createContext, useContext: Supplies optional onWikiLinkClick callback to nested VaultNotePill components
import React, { memo, useMemo, useEffect, useState, useRef, useCallback, createContext, useContext } from "react";
// Link: Next.js client-side router navigation for cross-page Vault note deep-linking
import Link from "next/link";
// ReactMarkdown: Renders raw Markdown strings into React DOM elements safely without `dangerouslySetInnerHTML`
// Components: TypeScript dictionary type mapping HTML tag names to custom React renderer functions
import ReactMarkdown, { type Components } from "react-markdown";
// remarkGfm: Remark plugin enabling GitHub-Flavored Markdown (tables, task checkboxes `- [ ]`, strikethrough, autolinks)
import remarkGfm from "remark-gfm";
// remarkMath: Remark plugin recognizing $inline$ and $$block$$ mathematical formulas
import remarkMath from "remark-math";
// rehypeKatex: Rehype plugin typesetting LaTeX math AST nodes via KaTeX
import rehypeKatex from "rehype-katex";
// rehypeHighlight: Rehype plugin applying lowlight/highlight.js syntax tokens to fenced code blocks with an explicit language tag
import rehypeHighlight from "rehype-highlight";
// PluggableList: Unified type definition for Remark/Rehype plugin tuples and configurations
import type { PluggableList } from "unified";
// copyTextToClipboard: Cross-browser clipboard writer (supports HTTPS Clipboard API and plain-HTTP LAN fallback)
import { copyTextToClipboard } from "@/lib/clipboard";
// rehypeSourceLines: Rehype AST plugin that tags block elements with `data-source-line` for Preview line-number gutters
import { rehypeSourceLines } from "@/lib/rehypeSourceLines";

// ── Obsidian Wiki-Link Context ───────────────────────────────────────────────

// WikiLinkConfig: Configuration options and callbacks provided to nested VaultNotePill components
// - onWikiLinkClick: optional in-place selection callback (e.g. inside /vault to switch notes in-place)
// - openInNewTab: boolean indicating whether note pills navigating via Next.js <Link> should open in a new browser tab (target="_blank")
export interface WikiLinkConfig {
  onWikiLinkClick?: (target: string) => void;
  openInNewTab?: boolean;
}

// WikiLinkContext: Supplies optional in-place selection callback or navigation options to Vault note pills.
// Supports both a raw callback function `(target: string) => void` (legacy pattern) and a structured `WikiLinkConfig` object.
// If an in-place callback is provided (e.g. inside /vault), clicking a pill switches the active note in-place.
// If omitted (e.g. in /chat or /hitl), clicking navigates to `/vault?note=${target}` in a new tab.
export const WikiLinkContext = createContext<WikiLinkConfig | ((target: string) => void) | undefined>(undefined);

// ── Obsidian Wiki-Link & LaTeX Preprocessor & Rich Markdown Renderer ─

// PROSE_LATEX_SYMBOLS: Lookup map converting bare LaTeX arrow/operator commands in plain prose
// (when emitted without `$` math delimiters, e.g. `Step 1 \rightarrow Step 2`) into clean Unicode characters.
// Formal math equations inside `$...$` or `$$...$$` are preserved intact and rendered by KaTeX.
const PROSE_LATEX_SYMBOLS: Record<string, string> = {
  "\\longleftrightarrow": "↔",
  "\\Longleftrightarrow": "⇔",
  "\\leftrightarrow": "↔",
  "\\Leftrightarrow": "⇔",
  "\\longrightarrow": "→",
  "\\Longrightarrow": "⇒",
  "\\longleftarrow": "←",
  "\\Longleftarrow": "⇐",
  "\\rightarrow": "→",
  "\\Rightarrow": "⇒",
  "\\leftarrow": "←",
  "\\Leftarrow": "⇐",
  "\\updownarrow": "↕",
  "\\Uparrow": "⇑",
  "\\Downarrow": "⇓",
  "\\uparrow": "↑",
  "\\downarrow": "↓",
  "\\mapsto": "↦",
  "\\implies": "⇒",
  "\\iff": "⇔",
  "\\to": "→",
  "\\gets": "←",
  "\\approx": "≈",
  "\\equiv": "≡",
  "\\neq": "≠",
  "\\leq": "≤",
  "\\geq": "≥",
};

// BARE_PROSE_LATEX_PATTERN: Matches bare LaTeX arrow/operator commands (longest-first) outside of math blocks.
const BARE_PROSE_LATEX_PATTERN = new RegExp(
  Object.keys(PROSE_LATEX_SYMBOLS)
    .sort((a, b) => b.length - a.length)
    .map((k) => k.replace(/\\/g, "\\\\") + "\\b")
    .join("|"),
  "g"
);

// isClosedInlineMathOnSameLine: Checks whether a `$` + number token opens a genuine inline LaTeX span
// (e.g. `$2^{\Omega(n)}$`, `$2n + 1$`, `$100 \text{ ms}$`) rather than standalone prose currency
// (e.g. `$50`, `$50–$100`, `$50 and $x = 1$`).
// - afterNumber: substring immediately following the matched `$<number>` token through the end of the segment
function isClosedInlineMathOnSameLine(afterNumber: string): boolean {
  if (!afterNumber) return false;
  const firstChar = afterNumber[0];

  // Immediate closing `$` (`$0.4$`) or unambiguous LaTeX continuation (`$2^{\Omega(n)}$`, `$2_i$`, `$2\pi$`)
  if (firstChar === "$" || /^[\\^_{}]/.test(firstChar)) {
    return true;
  }

  // Restrict inline-math pairing to the current line because single-dollar math cannot span lines
  const newlineIdx = afterNumber.indexOf("\n");
  const restOfLine = newlineIdx === -1 ? afterNumber : afterNumber.slice(0, newlineIdx);

  // Scan for the next unescaped single `$` delimiter on the same line (skipping `\$` and `$$`)
  for (let i = 0; i < restOfLine.length; i++) {
    if (restOfLine[i] === "\\") {
      i++; // Skip escaped character so `\$` is never mistaken for a closing delimiter
      continue;
    }
    if (restOfLine[i] !== "$") continue;
    if (restOfLine[i + 1] === "$") {
      // Encountered display-math `$$` before a closing `$` -> not an inline math span
      return false;
    }

    const beforeClose = restOfLine.slice(0, i);
    const charAfterClose = restOfLine[i + 1] ?? "";
    // Reject if the candidate closing `$` is preceded by whitespace/dash/punctuation (e.g. `$50 and $100`, `$50–$100`)
    // or immediately followed by a digit (which indicates the start of another currency amount like `$100`)
    const validMathEnd = /[a-zA-Z0-9})\]|!'°%]$/.test(beforeClose);
    const followedByCurrencyDigit = /\d/.test(charAfterClose);
    return validMathEnd && !followedByCurrencyDigit;
  }

  return false;
}

// PROSE_CURRENCY_PROTECTED_SPAN: Matches inline code spans (``...``, `...`) and display math blocks ($$...$$)
// so currency escaping never mutates literal code examples (e.g. `` `$50` ``) or display equations (`$$2^n$$`).
const PROSE_CURRENCY_PROTECTED_SPAN = /(``(?:[^`\n]|`(?!`))+``|`[^`\n]+`|\$\$[\s\S]*?\$\$)/g;

// escapeProseCurrency: Escapes standalone currency expressions (e.g. `$41.20`, `$150k`, `$50–$100`, `$1,200`)
// into `\$...` so remark-math does not mistakenly pair conversational currency figures across prose.
// Preserves genuine inline math expressions that start with digits (e.g. `$2^{\Omega(n)}$`, `$2n + 1$`, `$0.4$`).
function escapeProseCurrency(text: string): string {
  // Split on inline code and display math (odd indices are captured protected spans)
  const parts = text.split(PROSE_CURRENCY_PROTECTED_SPAN);
  return parts
    .map((part, idx) => {
      if (idx % 2 === 1) return part;

      // Match `$` + number (supporting optional comma thousands groups, decimals, and standalone k/M/B/T suffix)
      // when not preceded by a word character, `$`, or `\`.
      return part.replace(
        /(?<![\w$\\])\$(\d+(?:,\d{3})*(?:\.\d+)?(?:[kKmMbBtT](?!\w))?)/g,
        (match, _num, offset, str) => {
          const afterNumber = str.slice(offset + match.length);
          if (isClosedInlineMathOnSameLine(afterNumber)) {
            return match;
          }
          return `\\${match}`;
        }
      );
    })
    .join("");
}

// Strips trailing `.md` from note display labels so `[[Plan.md]]`, `` `Plan.md` ``, and `[[Plan]]` render identically
function formatNoteDisplay(rawDisplay: string): string {
  return rawDisplay.trim().replace(/\.md$/i, "");
}

// VaultNotePill: Renders an Obsidian [[Wiki-Link]] or Markdown note title as an unbroken glowing cyan badge.
// Interacts with WikiLinkContext to either perform an in-place note switch or open via Next.js <Link> in a new tab.
function VaultNotePill({ target, children }: { target: string; children: React.ReactNode }) {
  const context = useContext(WikiLinkContext);
  // Support both legacy functional context and structured WikiLinkConfig object
  const onWikiLinkClick = typeof context === "function" ? context : context?.onWikiLinkClick;
  // Default openInNewTab to true when onWikiLinkClick is omitted so external/chat contexts don't blow away active threads
  const openInNewTab = typeof context === "object" && context !== null && "openInNewTab" in context
    ? Boolean(context.openInNewTab)
    : true;

  // Strip heading anchors (e.g. "Table of Contents#6. Engineering" -> "Table of Contents") so the URL query param targets the file cleanly
  const baseTarget = target.split("#")[0].trim();

  const isExternalTab = !onWikiLinkClick && openInNewTab;

  const badge = (
    <span
      title={onWikiLinkClick ? `Vault Note: ${target}` : `Vault Note: ${target} (Click to open in new tab)`}
      className="inline-flex items-center gap-1.5 px-2 py-0.5 mx-0.5 my-0.5 rounded-lg text-xs font-medium bg-accent-cyan/10 border border-accent-cyan/25 text-accent-cyan hover:bg-accent-cyan/20 hover:border-accent-cyan/40 hover:shadow-[0_0_12px_rgba(56,189,248,0.18)] transition-all cursor-pointer align-baseline select-none group"
    >
      <span className="opacity-70 group-hover:opacity-100 text-[0.7rem] shrink-0 transition-opacity">📄</span>
      <span className="group-hover:underline underline-offset-2">{children}</span>
      {isExternalTab && (
        <span className="opacity-40 group-hover:opacity-80 text-[0.65rem] shrink-0 transition-opacity -ml-0.5" aria-hidden="true">
          ↗
        </span>
      )}
    </span>
  );

  if (onWikiLinkClick) {
    return (
      <button
        type="button"
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          onWikiLinkClick(target);
        }}
        className="inline border-0 bg-transparent p-0 align-baseline text-left font-normal cursor-pointer"
      >
        {badge}
      </button>
    );
  }

  return (
    <Link
      href={`/vault?note=${encodeURIComponent(baseTarget)}`}
      target={openInNewTab ? "_blank" : undefined}
      rel={openInNewTab ? "noopener noreferrer" : undefined}
      className="inline align-baseline no-underline"
    >
      {badge}
    </Link>
  );
}

// CALLOUT_THEMES: Theming configuration for Obsidian-style callout blocks (`> [!NOTE]`, `> [!TIP]`, etc.)
const CALLOUT_THEMES: Record<string, { icon: string; border: string; bg: string; text: string; label: string }> = {
  NOTE: { icon: "📝", border: "border-accent-cyan/40", bg: "bg-accent-cyan/10", text: "text-accent-cyan", label: "Note" },
  INFO: { icon: "ℹ️", border: "border-accent-cyan/40", bg: "bg-accent-cyan/10", text: "text-accent-cyan", label: "Info" },
  TIP: { icon: "💡", border: "border-accent-emerald/40", bg: "bg-accent-emerald/10", text: "text-accent-emerald", label: "Tip" },
  WARNING: { icon: "⚠️", border: "border-accent-amber/40", bg: "bg-accent-amber/10", text: "text-accent-amber", label: "Warning" },
  CAUTION: { icon: "🚨", border: "border-accent-rose/40", bg: "bg-accent-rose/10", text: "text-accent-rose", label: "Caution" },
  IMPORTANT: { icon: "❗", border: "border-accent-rose/40", bg: "bg-accent-rose/10", text: "text-accent-rose", label: "Important" },
  DANGER: { icon: "🔥", border: "border-accent-rose/40", bg: "bg-accent-rose/10", text: "text-accent-rose", label: "Danger" },
  TODO: { icon: "📌", border: "border-accent-violet/40", bg: "bg-accent-violet/10", text: "text-accent-violet", label: "Todo" },
  EXAMPLE: { icon: "🔍", border: "border-accent-violet/40", bg: "bg-accent-violet/10", text: "text-accent-violet", label: "Example" },
};

/**
 * ObsidianCallout: Detects and renders callout banners (`> [!TYPE] Title`) with distinct iconography and colors.
 * Falls back to standard blockquote presentation if no callout pattern is found.
 */
function ObsidianCallout({ children, sourceLine }: { children: React.ReactNode; sourceLine?: string }) {
  // Extract text from React child elements to check for `[!TYPE]` syntax
  const childArray = React.Children.toArray(children);
  const firstChild = childArray[0];

  if (React.isValidElement(firstChild)) {
    const pChildren = (firstChild.props as { children?: React.ReactNode })?.children;
    const textContent = Array.isArray(pChildren)
      ? pChildren.map((c) => (typeof c === "string" ? c : "")).join("")
      : typeof pChildren === "string"
      ? pChildren
      : "";

    const calloutMatch = textContent.match(/^\[!([a-zA-Z]+)\](?:\s+(.*))?/);
    if (calloutMatch) {
      const typeKey = calloutMatch[1].toUpperCase();
      const theme = CALLOUT_THEMES[typeKey] || CALLOUT_THEMES.NOTE;
      const customTitle = calloutMatch[2]?.trim() || theme.label;

      return (
        <div
          data-source-line={sourceLine}
          className={`my-3.5 rounded-xl border ${theme.border} ${theme.bg} p-3.5 space-y-2 text-xs`}
        >
          <div className={`flex items-center gap-2 font-semibold uppercase tracking-wider ${theme.text}`}>
            <span>{theme.icon}</span>
            <span>{customTitle}</span>
          </div>
          <div className="text-text-primary/90 leading-relaxed space-y-1">
            {childArray.slice(1)}
          </div>
        </div>
      );
    }
  }

  // Standard blockquote fallback
  return (
    <blockquote
      data-source-line={sourceLine}
      className="border-l-2 border-accent-cyan/70 bg-accent-cyan/5 px-3.5 py-2 my-2.5 rounded-r-xl text-text-secondary space-y-1"
    >
      {children}
    </blockquote>
  );
}

// ── Markdown Code Fence Sanitizer & Splitter ─────────────────────────────────

// FenceStackFrame: Tracks an open code fence boundary within the line-by-line fence parser.
// - lineIndex: 0-based array index of the line where this code fence was declared
// - indent: Leading whitespace indentation (e.g. "  " or "\t") preceding the fence characters
// - char: The fence delimiter character, either "`" (backtick) or "~" (tilde)
// - count: Quantity of consecutive fence characters (e.g. 3 for "```", 4 for "````")
// - rawInfo: Full text following the fence characters on that line (e.g. "markdown", " json", "typescript")
// - hasNested: Flag indicating whether an inner code block was opened while this block was active
// - maxInnerFenceCount: Maximum delimiter length observed among all nested inner fences
interface FenceStackFrame {
  lineIndex: number;
  indent: string;
  char: string;
  count: number;
  rawInfo: string;
  hasNested: boolean;
  maxInnerFenceCount: number;
}

// CodeBlockSegment: Represents a contiguous slice of Markdown text categorized as either code or plain prose.
// Used by splitFencedCodeBlocks to safeguard multi-backtick blocks during Obsidian and KaTeX pre-processing.
export interface CodeBlockSegment {
  isCode: boolean;
  text: string;
}

/**
 * sanitizeMarkdownFences: Deterministic healing pass for malformed or nested LLM code fences.
 *
 * Why this exists:
 * LLMs frequently generate prompts, README templates, or tutorials that contain example code blocks.
 * Almost universally, LLMs emit standard triple backticks (```) for BOTH the outer container and the
 * inner example snippet. Under the CommonMark specification (§4.5):
 * 1. Code blocks do NOT nest.
 * 2. Any line with at least 3 backticks and NO info string closes the active code block immediately.
 *
 * Consequently, when the inner example snippet closes, CommonMark terminates the outer block prematurely.
 * Subsequent lines leak into plain prose (re-starting numbered lists at "1."), and the outer block's
 * intended closing fence is misinterpreted as OPENING a brand new code block—swallowing subsequent
 * headings, answers, and note links into an inverted, monospaced code container.
 *
 * How this heals it:
 * 1. Scans fences line-by-line using a fence stack.
 * 2. When an open code block encounters another fence with an info string (e.g. ```` ```markdown ```` or ```` ```json ````)
 *    or relative sub-indentation, it recognizes that an inner block was spawned.
 * 3. Upon reaching the matching closing fence, it automatically promotes the outer block's opening and
 *    closing fences to `N = Math.max(outerCount, maxInnerCount + 1, 4)` backticks (e.g. ```` ```` ````).
 *    Under CommonMark, an outer fence of length 4+ treats all inner 3-backtick lines as literal code text!
 * 4. Automatically detects unclosed trailing fences (common in streaming or token-truncated LLM outputs)
 *    and appends the matching closing fence to prevent downstream layout corruption.
 */
export function sanitizeMarkdownFences(raw: string): string {
  if (!raw) return "";

  const lines = raw.split("\n");
  // Matches a code fence line: optional leading indent, 3+ backticks or tildes, followed by raw info string
  const fenceRegex = /^([ \t]*)(`{3,}|~{3,})([^\n`~]*)$/;

  const stack: FenceStackFrame[] = [];
  // Map of lineIndex -> replacement string for modified opening and closing fence lines
  const modifications = new Map<number, string>();

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const match = line.match(fenceRegex);
    if (!match) continue;

    const indent = match[1];
    const fenceChars = match[2];
    const char = fenceChars[0];
    const count = fenceChars.length;
    const rawInfo = match[3];
    const info = rawInfo.trim();

    if (stack.length === 0) {
      // Starting a top-level code block
      stack.push({
        lineIndex: i,
        indent,
        char,
        count,
        rawInfo,
        hasNested: false,
        maxInnerFenceCount: 0,
      });
    } else {
      const currentBlock = stack[stack.length - 1];

      if (stack.length === 1) {
        // In CommonMark, a closing fence CANNOT have an info string.
        // Therefore, any fence line with a non-empty info string (e.g. ```markdown or ```json),
        // or one that is indented deeper than the outer block, is unambiguously opening a nested block.
        const isInnerOpen = info !== "" || indent.length > currentBlock.indent.length;

        if (isInnerOpen) {
          stack.push({
            lineIndex: i,
            indent,
            char,
            count,
            rawInfo,
            hasNested: false,
            maxInnerFenceCount: 0,
          });
          currentBlock.hasNested = true;
          currentBlock.maxInnerFenceCount = Math.max(currentBlock.maxInnerFenceCount, count);
        } else if (char === currentBlock.char && count >= currentBlock.count && info === "") {
          // Cleanly closing the top-level block
          const top = stack.pop()!;
          if (top.hasNested) {
            // Promote outer opening and closing fences so CommonMark encapsulates all inner fences
            const newCount = Math.max(top.count, top.maxInnerFenceCount + 1, 4);
            modifications.set(top.lineIndex, `${top.indent}${top.char.repeat(newCount)}${top.rawInfo}`);
            modifications.set(i, `${indent}${char.repeat(newCount)}`);
          }
        }
      } else {
        // stack.length > 1: currently traversing inside a nested code block
        const isDeeperOpen = info !== "" || indent.length > currentBlock.indent.length;

        if (isDeeperOpen) {
          // Deeper nested code block (e.g. triple nesting)
          stack.push({
            lineIndex: i,
            indent,
            char,
            count,
            rawInfo,
            hasNested: false,
            maxInnerFenceCount: 0,
          });
          const parent = stack[0];
          parent.hasNested = true;
          parent.maxInnerFenceCount = Math.max(parent.maxInnerFenceCount, count);
        } else if (char === currentBlock.char && count >= currentBlock.count && info === "") {
          // Closing the inner nested block
          const closed = stack.pop()!;
          const parent = stack[0];
          parent.hasNested = true;
          parent.maxInnerFenceCount = Math.max(parent.maxInnerFenceCount, closed.count, count);
        }
      }
    }
  }

  // Handle any unclosed blocks (e.g. streaming LLM responses or token truncation)
  let trailingCloses = "";
  while (stack.length > 0) {
    const unclosed = stack.pop()!;
    if (stack.length === 0) {
      // Top-level block reached the end of the text without a closing fence
      if (unclosed.hasNested) {
        const newCount = Math.max(unclosed.count, unclosed.maxInnerFenceCount + 1, 4);
        modifications.set(unclosed.lineIndex, `${unclosed.indent}${unclosed.char.repeat(newCount)}${unclosed.rawInfo}`);
        trailingCloses += `\n${unclosed.indent}${unclosed.char.repeat(newCount)}`;
      } else {
        trailingCloses += `\n${unclosed.indent}${unclosed.char.repeat(unclosed.count)}`;
      }
    }
  }

  // Reassemble lines with modifications applied
  let result = lines.map((line, idx) => (modifications.has(idx) ? modifications.get(idx)! : line)).join("\n");
  if (trailingCloses) {
    result += trailingCloses;
  }

  return result;
}

/**
 * splitFencedCodeBlocks: Slices a Markdown document into alternating prose and code block segments.
 *
 * Accommodates fenced code blocks of arbitrary length (3, 4, 5+ backticks or tildes).
 * Guarantees that joining all segment texts matches the input string exactly, ensuring
 * zero character loss or text drift during subsequent Obsidian wiki-link or LaTeX transformations.
 */
export function splitFencedCodeBlocks(raw: string): CodeBlockSegment[] {
  // Regex matching any fenced code block (3+ backticks or tildes) with matching closing fence
  const FENCED_BLOCK_PATTERN = /(?:^|\n)([ \t]*(`{3,}|~{3,})[^\n`~]*\n[\s\S]*?\n[ \t]*\2[ \t]*(?:\n|$))/g;
  const segments: CodeBlockSegment[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = FENCED_BLOCK_PATTERN.exec(raw)) !== null) {
    // If the matched string started with a newline separator, exclude it from the code slice
    const matchStart = match.index + (match[0].startsWith("\n") ? 1 : 0);
    const codeBlock = match[1];

    if (matchStart > lastIndex) {
      segments.push({ isCode: false, text: raw.slice(lastIndex, matchStart) });
    }
    segments.push({ isCode: true, text: codeBlock });
    lastIndex = matchStart + codeBlock.length;
    FENCED_BLOCK_PATTERN.lastIndex = lastIndex;
  }

  if (lastIndex < raw.length) {
    segments.push({ isCode: false, text: raw.slice(lastIndex) });
  }

  return segments;
}

// escapeInlineMathDollars: Rewrites escaped literal currency `\$` inside `$...$` inline math spans to `{\char36}`.
// Why: micromark-extension-math (remark-math) scans `$...$` with zero backslash-escape awareness and terminates
// the math span at the first `$`, so `$\ge\$160\text{k}$` breaks into `\ge\` (KaTeX parse error) + `160\text{k}$`.
// Replacing `\$` with `{\char36}` removes the literal `$` before remark-math tokenizes while rendering `$` in KaTeX.
function escapeInlineMathDollars(inner: string): string {
  // Consume `\\` as an escaped pair first so `\\$` remains `\\` + `$` rather than mutating an escaped backslash
  return inner.replace(/\\([\s\S])/g, (match, ch: string) => (ch === "$" ? "{\\char36}" : match));
}

// Converts Obsidian `[[Target|Alias]]` / `[[Target]]` syntax and backtick-wrapped `.md` note filenames
// into `#wikilink:` links so VaultNotePill handles all Vault note references uniformly.
function convertObsidianNoteLinks(text: string): string {
  // A. Match backtick-wrapped wikilinks (`[[target|alias]]` or ``[[target]]``) OR bare wikilinks ([[target|alias]] or [[target]])
  let result = text.replace(
    /`{1,2}\s*\[\[([^\]|]+)(?:\|([^\]]+))?\]\]\s*`{1,2}|\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g,
    (_match, t1?: string, a1?: string, t2?: string, a2?: string) => {
      // Strip trailing backslash left behind by GFM table-escaped `[[Target\|Alias]]` syntax
      const target = (t1 || t2 || "").replace(/\\$/, "").trim();
      const alias = (a1 || a2 || "").trim();
      const rawDisplay = alias || target.split("/").pop() || target;
      const display = formatNoteDisplay(rawDisplay);
      const encodedTarget = encodeURIComponent(target);
      return `[${display}](#wikilink:${encodedTarget})`;
    }
  );

  // B. Convert backtick-wrapped Markdown note titles (e.g. `1.1. Section Instructions.md`, `Plan.md`, `Tasks.md`, `Toilet/Kohler.md`)
  //    into #wikilink: links so all note titles and paths share the unified VaultNotePill representation instead of splitting
  //    between inline code boxes and Vault pills. Excludes CLI commands and wildcard/placeholder patterns (`Project - *.md`, `<Name>.md`).
  result = result.replace(
    /`([^`\n*?<>"{}$]+\.md)`/g,
    (match, noteFile: string) => {
      const trimmed = noteFile.trim();
      if (/^(python|uv|git|npm|node|npx|pip|pytest|ruff)\b/i.test(trimmed) || trimmed.startsWith("-")) {
        return match;
      }
      const cleanTarget = trimmed.replace(/^(\/?Vault\/|\.\/)/i, "");
      const display = formatNoteDisplay(cleanTarget.split("/").pop() || cleanTarget);
      const encodedTarget = encodeURIComponent(cleanTarget);
      return `[${display}](#wikilink:${encodedTarget})`;
    }
  );

  return result;
}

// PreprocessMarkdownOptions: Optional preprocessing flags for `preprocessObsidianMarkdown`
// - autoDetectCodeBlocks: when true, wraps raw unfenced code runs (user chat pastes) in language-tagged fences
export interface PreprocessMarkdownOptions {
  autoDetectCodeBlocks?: boolean;
}

// CodeLineInfo: Line-level heuristic classification used by `autoFenceUnfencedCode`
interface CodeLineInfo {
  score: number;
  indent: number;
  langHint?: string;
  isBlank: boolean;
  isHashComment: boolean;
  isDivider: boolean;
  isListMarker: boolean;
  isMarkdownHeading: boolean;
  isClosingBrace: boolean;
  isStrong: boolean;
}

// Counts leading horizontal indentation columns (spaces = 1, tabs = 4)
function measureIndent(line: string): number {
  let count = 0;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === " ") {
      count += 1;
    } else if (ch === "\t") {
      count += 4;
    } else {
      break;
    }
  }
  return count;
}

// Strips `stripCols` leading columns from a line (expanding leading tabs to 4 spaces); blank lines collapse to `""`
function dedentLineBy(line: string, stripCols: number): string {
  if (line.trim() === "") return "";
  if (stripCols <= 0) return line;
  let expandedLeading = "";
  let idx = 0;
  while (idx < line.length && (line[idx] === " " || line[idx] === "\t")) {
    expandedLeading += line[idx] === "\t" ? "    " : " ";
    idx++;
  }
  const trimmedLeading = expandedLeading.slice(Math.min(stripCols, expandedLeading.length));
  return `${trimmedLeading}${line.slice(idx)}`;
}

// Classifies a single line of unfenced user text as strong code, structural code, comment, boundary, or prose
function classifyCodeLine(line: string): CodeLineInfo {
  const indent = measureIndent(line);
  const trimmed = line.trim();

  if (trimmed === "") {
    return {
      score: 0,
      indent,
      isBlank: true,
      isHashComment: false,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  // Markdown horizontal rules (`---`, `***`, `___`) act as hard boundaries around pasted code
  if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
    return {
      score: -5,
      indent,
      isBlank: false,
      isHashComment: false,
      isDivider: true,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  // Top-level Markdown ordered/unordered list markers (keeps tight multi-line lists and numbered prompts unfenced)
  if (indent <= 3 && /^(\d+[.)]|[-*+•])\s+/.test(trimmed)) {
    return {
      score: -3,
      indent,
      isBlank: false,
      isHashComment: false,
      isDivider: false,
      isListMarker: true,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  // Multi-hash Markdown headings (`## `, `### `, ...) must never be absorbed into code blocks
  if (/^#{2,6}\s/.test(trimmed)) {
    return {
      score: -3,
      indent,
      isBlank: false,
      isHashComment: false,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: true,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  // C/C++ `#include` preprocessor directive (check before single-hash comment handling)
  if (/^#include\s*[<"].*[>"]/.test(trimmed)) {
    return {
      score: 3,
      indent,
      langHint: "cpp",
      isBlank: false,
      isHashComment: false,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: true,
    };
  }

  // Single-hash lines (`# ...`): indented `#` comments inside code score +1; unindented `#` lines stay neutral
  // unless contiguous above a confirmed code block or part of a multi-line commented-out code run
  if (/^#(?!#)/.test(trimmed)) {
    return {
      score: indent >= 2 ? 1 : 0,
      indent,
      isBlank: false,
      isHashComment: true,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  const makeStrong = (langHint?: string): CodeLineInfo => ({
    score: 3,
    indent,
    langHint,
    isBlank: false,
    isHashComment: false,
    isDivider: false,
    isListMarker: false,
    isMarkdownHeading: false,
    isClosingBrace: false,
    isStrong: true,
  });

  // ── Strong Python declarations & control flow ──────────────────────────────
  if (
    /^(?:async\s+)?def\s+[A-Za-z_]\w*\s*\(/.test(trimmed) ||
    /^class\s+[A-Za-z_]\w*(?:\s*\([^)]*\))?\s*:/.test(trimmed) ||
    /^from\s+[A-Za-z_][\w.]*\s+import\s+/.test(trimmed) ||
    /^import\s+[A-Za-z_][\w.]*(?:\s+as\s+\w+)?(?:\s*,\s*[A-Za-z_][\w.]*)*\s*(?:#.*)?$/.test(trimmed) ||
    /^@[A-Za-z_][\w.]*(?:\([^)]*\))?\s*$/.test(trimmed) ||
    /^Traceback \(most recent call last\):$/.test(trimmed)
  ) {
    return makeStrong("python");
  }

  // Python-style colon control flow (strip trailing `# comment` first so `if node.left: # ...` ends with `:`)
  const noHashComment = trimmed.replace(/\s+#.*$/, "").trim();
  if (
    /^(?:else|try|finally):$/.test(noHashComment) ||
    (/^(?:if|elif|else\s+if|for|while|with|except|match|case)\b.*:$/.test(noHashComment) &&
      (indent >= 2 ||
        /^for\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s+in\s+/.test(noHashComment) ||
        /[()[\]=<>!.]|\b(?:not|and|or|True|False|None)\b/.test(noHashComment)))
  ) {
    return makeStrong("python");
  }

  // `return` statement: indented inside a function OR concise unindented code expression
  if (
    /^return(?:\s+.+)?\s*;?\s*(?:#.*|\/\/.*)?$/.test(trimmed) &&
    (indent >= 2 ||
      /^return(?:\s+(?:None|True|False|null|true|false|not\s+\w+|[A-Za-z_]\w*(?:\([^)]*\)|\[[^\]]*\]|\.[A-Za-z_]\w*)*|-?\d+(?:\.\d+)?|\[[^\]]*\]|\{[^}]*\}))?\s*;?\s*(?:#.*|\/\/.*)?$/.test(
        trimmed
      ))
  ) {
    return makeStrong();
  }

  // ── Strong JS / TS / Java / C++ / Rust / Go / SQL statements ───────────────
  if (/^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\(/.test(trimmed)) {
    return makeStrong("javascript");
  }
  if (/^(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w${}\[\],\s]*\s*(?::[^=]+)?=\s*/.test(trimmed)) {
    const isTyped = /^(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*:[^=]+=/.test(trimmed);
    return makeStrong(isTyped ? "typescript" : "javascript");
  }
  if (
    /^(?:export\s+)?(?:interface|type)\s+[A-Za-z_$][\w$]*\s*(?:<[^>]+>)?\s*(?:=|\{)/.test(trimmed) ||
    /^(?:import\s+(?:\{[^}]+\}|\*\s+as\s+\w+|[A-Za-z_$][\w$]*)\s+from\s+["']|import\s+["'])/.test(trimmed)
  ) {
    return makeStrong("typescript");
  }
  if (
    /^(?:public|private|protected|static|final|abstract)\s+(?:class|interface|enum|void|int|String|boolean|static)\b/.test(
      trimmed
    )
  ) {
    return makeStrong("java");
  }
  if (/^(?:std::|int\s+main\s*\()/.test(trimmed)) {
    return makeStrong("cpp");
  }
  if (/^(?:pub\s+)?fn\s+[a-z_]\w*\s*(?:<[^>]+>)?\s*\(/.test(trimmed)) {
    return makeStrong("rust");
  }
  if (/^func\s+(?:\([^)]+\)\s+)?[A-Za-z_]\w*\s*\(/.test(trimmed)) {
    return makeStrong("go");
  }
  if (/^(?:if|else\s+if|for|while|switch|catch)\s*\([^)]*\)\s*\{\s*(?:\/\/.*)?$/.test(trimmed)) {
    return makeStrong("javascript");
  }
  if (/^(?:console\.log|System\.out\.print|fmt\.Print|println!|printf)\s*\(/.test(trimmed)) {
    const langHint = trimmed.startsWith("console.")
      ? "javascript"
      : trimmed.startsWith("System.")
      ? "java"
      : trimmed.startsWith("fmt.")
      ? "go"
      : trimmed.startsWith("println!")
      ? "rust"
      : "c";
    return makeStrong(langHint);
  }
  if (
    /^(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|CREATE\s+(?:TABLE|INDEX|VIEW)|ALTER\s+TABLE|DROP\s+TABLE|WITH\s+\w+\s+AS)\b/.test(
      trimmed
    )
  ) {
    return makeStrong("sql");
  }

  // ── Structural code statements (score = 2) ─────────────────────────────────
  const isAssignment =
    /^[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*(?:\[[^\]]+\]|\.[A-Za-z_]\w*)*\s*(?:\+|-|\*|\/|\/\/|%|&|\||\^|<<|>>)?=(?!=)\s*\S/.test(
      trimmed
    );
  const isMethodCall = /^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\s*\(.*\)\s*;?\s*(?:#.*|\/\/.*)?$/.test(trimmed);
  const isSnakeCall = /^[a-z_][a-z0-9_]*\([^)]*\)\s*;?\s*(?:#.*|\/\/.*)?$/.test(trimmed);
  const isClosingBrace = /^[}\])]+[,;]?(?:\s*(?:else|catch|finally)\b.*\{)?\s*(?:\/\/.*|#.*)?$/.test(trimmed);
  const isSemicolonStmt = /[=(){}.]|->|::/.test(trimmed) && /;\s*(?:\/\/.*)?$/.test(trimmed);

  if (isAssignment || isMethodCall || isSnakeCall || isClosingBrace || isSemicolonStmt) {
    return {
      score: 2,
      indent,
      isBlank: false,
      isHashComment: false,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace,
      isStrong: false,
    };
  }

  // C/JS/Java-style single-line comment inside or adjacent to code
  if (/^\/\//.test(trimmed)) {
    return {
      score: 1,
      indent,
      isBlank: false,
      isHashComment: false,
      isDivider: false,
      isListMarker: false,
      isMarkdownHeading: false,
      isClosingBrace: false,
      isStrong: false,
    };
  }

  // Unindented conversational prose penalty so English sentences cleanly terminate code runs
  const wordCount = trimmed.split(/\s+/).length;
  const hasCodePunctuation = /[={}[\];]|->|=>|::/.test(trimmed);
  const isProse = indent === 0 && (/[?!]$|\.\.\.$/.test(trimmed) || (wordCount >= 5 && !hasCodePunctuation));

  return {
    score: isProse ? -2 : 0,
    indent,
    isBlank: false,
    isHashComment: false,
    isDivider: false,
    isListMarker: false,
    isMarkdownHeading: false,
    isClosingBrace: false,
    isStrong: false,
  };
}

/**
 * inferCodeLanguage: Infers a concise `highlight.js` language tag (e.g. `"python"`, `"typescript"`, `"sql"`)
 * from an array of code lines by tallying declaration hints and language-specific tokens.
 * Returns `""` when no language stands out cleanly so untagged blocks stay unhighlighted.
 */
export function inferCodeLanguage(lines: string[]): string {
  const votes = new Map<string, number>();
  const addVote = (lang: string, weight: number) => {
    votes.set(lang, (votes.get(lang) ?? 0) + weight);
  };

  for (const line of lines) {
    const info = classifyCodeLine(line);
    if (info.langHint) {
      addVote(info.langHint, 3);
    }
    const t = line.trim();
    if (!t) continue;

    // Secondary Python signals (self, None/True/False, deque, `# ` comments, `def __init__`, `-> list[...]`)
    if (
      /\bself\./.test(t) ||
      /\b(?:None|True|False|elif|deque)\b/.test(t) ||
      /^#\s/.test(t) ||
      /\bdef\s+\w+\(/.test(t) ||
      /->\s*(?:list|dict|set|tuple|bool|int|str|None)\b/.test(t)
    ) {
      addVote("python", 1);
    }
    // Secondary JS/TS signals
    if (/\b(?:console\.log|===|!==)\b/.test(t) || /=>\s*\{/.test(t)) {
      addVote("javascript", 1);
    }
    if (/\b(?:interface|readonly|keyof)\b/.test(t) || /:\s*(?:string|number|boolean|React\.)\b/.test(t)) {
      addVote("typescript", 2);
    }
    // Secondary SQL signals
    if (/\b(?:FROM|WHERE|GROUP BY|ORDER BY|INNER JOIN|LEFT JOIN)\b/.test(t)) {
      addVote("sql", 1);
    }
  }

  let bestLang = "";
  let bestScore = 0;
  for (const [lang, score] of votes.entries()) {
    if (score > bestScore) {
      bestLang = lang;
      bestScore = score;
    }
  }

  // Prefer `typescript` over `javascript` when TS-specific constructs co-occur with JS syntax
  if (bestLang === "javascript" && (votes.get("typescript") ?? 0) > 0) {
    return "typescript";
  }

  return bestScore >= 2 ? bestLang : "";
}

/**
 * autoFenceUnfencedCode: Detects raw unfenced code pastes inside user messages and wraps each
 * detected code run in a language-tagged Markdown code fence (` ```python `, ` ```ts `, etc.).
 *
 * Designed strictly for already-split non-code segments so existing fenced code blocks are untouched.
 * Protects LeetCode-style leading `#` comment headers (when directly contiguous above code) from
 * rendering as giant `<h1>` headings, while preserving Markdown dividers (`---`), lists, and prose.
 */
export function autoFenceUnfencedCode(text: string): string {
  if (!text) return "";
  const normalized = text.replace(/\r\n/g, "\n");
  const lines = normalized.split("\n");
  const info = lines.map(classifyCodeLine);

  // Predicate determining whether a non-blank line after a blank gap cleanly continues an active code block
  const continuesAfterBlank = (idx: number): boolean => {
    const item = info[idx];
    if (item.isDivider || item.isListMarker || item.isMarkdownHeading) return false;
    return item.score >= 2 || item.isClosingBrace || (item.indent >= 2 && item.score >= 0);
  };

  const blocks: Array<{ start: number; end: number; strippedLines?: string[] }> = [];
  let i = 0;

  while (i < lines.length) {
    const cur = info[i];

    // Special case: contiguous run of >= 2 single-hash `#` lines (`indent === 0`) that are commented-out code
    if (cur.isHashComment && cur.indent === 0) {
      let j = i;
      while (j < lines.length && info[j].isHashComment && info[j].indent === 0) {
        j++;
      }
      // If uncommented code immediately follows this `#` header run, let the main detector start at `j`
      // and absorb `[i .. j - 1]` backwards into one unified code block
      if (j < lines.length && info[j].score >= 2 && !info[j].isDivider && !info[j].isListMarker) {
        i = j;
        continue;
      }
      // Otherwise check whether the `#` lines themselves are commented-out code (e.g. `# class TreeNode:`)
      if (j - i >= 2) {
        const stripped = lines.slice(i, j).map((l) => l.replace(/^#\s?/, ""));
        const strippedInfo = stripped.map(classifyCodeLine);
        const totalStrippedScore = strippedInfo.reduce((sum, s) => sum + s.score, 0);
        const hasStrongStripped = strippedInfo.some((s) => s.isStrong);
        if (totalStrippedScore >= 4 && hasStrongStripped) {
          blocks.push({ start: i, end: j - 1, strippedLines: stripped });
          i = j;
          continue;
        }
      }
      i = j;
      continue;
    }

    // Start a candidate run only on lines with strong or structural code confidence (`score >= 2`)
    if (cur.score < 2 || cur.isDivider || cur.isListMarker || cur.isMarkdownHeading) {
      i++;
      continue;
    }

    let start = i;
    let end = i;
    let cursor = i + 1;

    while (cursor < lines.length) {
      const next = info[cursor];
      if (next.isDivider || next.isListMarker || next.isMarkdownHeading) {
        break;
      }

      if (next.isBlank) {
        // Bridge up to 2 consecutive blank lines only when the next non-blank line continues code
        let lookahead = cursor;
        while (lookahead < lines.length && info[lookahead].isBlank && lookahead - cursor < 2) {
          lookahead++;
        }
        if (lookahead < lines.length && !info[lookahead].isBlank && continuesAfterBlank(lookahead)) {
          end = lookahead;
          cursor = lookahead + 1;
          continue;
        }
        break;
      }

      if (next.score >= 1 || (next.indent >= 2 && next.score >= 0)) {
        end = cursor;
        cursor++;
        continue;
      }

      break;
    }

    // Trim any trailing blank lines inside the matched range
    while (end > start && info[end].isBlank) {
      end--;
    }

    // Absorb contiguous leading `#` comment lines (LeetCode's `# Definition for a binary tree node.` header)
    const prevBlockEnd = blocks.length > 0 ? blocks[blocks.length - 1].end : -1;
    while (start - 1 > prevBlockEnd && info[start - 1].isHashComment) {
      start--;
    }

    // Validate minimum non-blank line count and cumulative code confidence before fencing
    let nonBlankCount = 0;
    let totalScore = 0;
    for (let k = start; k <= end; k++) {
      if (!info[k].isBlank) {
        nonBlankCount++;
        totalScore += info[k].score;
      }
    }

    if (nonBlankCount >= 2 && totalScore >= 4) {
      blocks.push({ start, end });
      i = end + 1;
    } else {
      i = end + 1;
    }
  }

  if (blocks.length === 0) return normalized;

  // Rebuild text with detected code blocks wrapped in language-tagged backtick fences
  const outLines: string[] = [];
  let lineCursor = 0;

  for (const block of blocks) {
    while (lineCursor < block.start) {
      outLines.push(lines[lineCursor]);
      lineCursor++;
    }

    // Ensure a blank separator line between preceding prose and the opening code fence
    if (outLines.length > 0 && outLines[outLines.length - 1].trim() !== "") {
      outLines.push("");
    }

    const rawSlice = lines.slice(block.start, block.end + 1);
    // Dedent common leading indentation on non-blank lines (e.g. 8-space snippets pasted from an IDE)
    let minIndent = Infinity;
    for (let k = 0; k < rawSlice.length; k++) {
      if (rawSlice[k].trim() !== "") {
        minIndent = Math.min(minIndent, measureIndent(rawSlice[k]));
      }
    }
    const dedentCols = Number.isFinite(minIndent) && minIndent > 0 ? minIndent : 0;
    const dedented = rawSlice.map((l) => dedentLineBy(l, dedentCols));

    const lang = inferCodeLanguage(block.strippedLines ?? dedented);
    // Choose a fence length longer than any backtick run inside the pasted code
    let maxBackticks = 2;
    for (const l of dedented) {
      const m = l.match(/`{3,}/g);
      if (m) {
        for (const run of m) {
          maxBackticks = Math.max(maxBackticks, run.length);
        }
      }
    }
    const fence = "`".repeat(maxBackticks + 1);

    outLines.push(`${fence}${lang}`);
    outLines.push(...dedented);
    outLines.push(fence);

    lineCursor = block.end + 1;

    // Ensure a blank separator line before immediately following non-blank prose
    if (lineCursor < lines.length && lines[lineCursor].trim() !== "") {
      outLines.push("");
    }
  }

  while (lineCursor < lines.length) {
    outLines.push(lines[lineCursor]);
    lineCursor++;
  }

  return outLines.join("\n");
}

// Converts Obsidian `[[Target|Alias]]` / `[[Target]]` syntax, backticked `.md` note titles (`Plan.md`),
// escapes conversational currency figures, heals malformed/nested code fences, optionally auto-fences raw
// pasted code in user messages, and normalizes LaTeX math delimiters outside of fenced code blocks.
export function preprocessObsidianMarkdown(raw: string, options?: PreprocessMarkdownOptions): string {
  if (!raw) return "";

  // 1. Sanitize code fences: promote nested outer fences to 4+ backticks and auto-close unclosed streaming blocks
  const sanitized = sanitizeMarkdownFences(raw);

  // 2. Split on fenced code blocks (handling 3, 4, 5+ backticks/tildes) so raw drafts inside code fences stay untouched
  let segments = splitFencedCodeBlocks(sanitized);

  // 2b. Optional user-message pass: auto-fence raw unfenced code pastes, then re-split so newly fenced blocks
  //     become `isCode: true` and are shielded from Obsidian [[wiki-links]], currency `$`, and LaTeX transforms
  if (options?.autoDetectCodeBlocks) {
    const withAutoFences = segments
      .map((segment) => (segment.isCode ? segment.text : autoFenceUnfencedCode(segment.text)))
      .join("");
    segments = splitFencedCodeBlocks(sanitizeMarkdownFences(withAutoFences));
  }

  return segments
    .map((segment) => {
      // Code blocks remain completely untouched by prose transforms
      if (segment.isCode) return segment.text;

      // 1. Escape conversational currency amounts ($150k, $41.20, $50–$100) before math delimiter evaluation
      let processed = escapeProseCurrency(segment.text);

      // 2. Normalize LaTeX delimiter variants \(...\) -> $...$ (trimming inner padding) and \[...\] -> $$...$$
      processed = processed
        .replace(/\\\(([\s\S]*?)\\\)/g, (match, inner: string) => {
          const trimmed = inner.trim();
          return trimmed ? `$${trimmed}$` : match;
        })
        .replace(/\\\[([\s\S]*?)\\\]/g, (_m, inner) => `\n$$\n${inner.trim()}\n$$\n`);

      // 3. Auto-escape unescaped underscores inside \text{...} in math so snake_case identifiers don't fail in KaTeX
      processed = processed.replace(/\\text\{([^}]+)\}/g, (_m, inner) => {
        return `\\text{${inner.replace(/(?<!\\)_/g, "\\_")}}`;
      });

      // 4. Split by inline code spans, display math ($$...$$), and escape-aware inline math ($...$) using a single
      //    capturing group so odd indices hold protected/math tokens and even indices hold plain prose.
      //    Note: `(?:\\.|[^$\\\n])+?` keeps `\$` paired inside `$...$` instead of closing early at the escaped dollar.
      const mathSegments = processed.split(
        /(``(?:[^`\n]|`(?!`))+``|`[^`\n]+`|\$\$[\s\S]*?\$\$|(?<!\\)\$(?!\$)(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$(?!\$))/g
      );

      return mathSegments
        .map((subSegment, mathIndex) => {
          // Odd indices are inline code, display math ($$...$$), or inline math ($...$)
          if (mathIndex % 2 === 1) {
            if (subSegment.startsWith("`") && subSegment.endsWith("`")) {
              // Preserve raw LaTeX/arrows inside inline code while still converting backticked Obsidian note links
              return convertObsidianNoteLinks(subSegment);
            }
            if (subSegment.startsWith("$$") && subSegment.endsWith("$$") && subSegment.length >= 4) {
              // Display math blocks handle `\$` safely inside `$$...$$`
              return subSegment;
            }
            if (subSegment.startsWith("$") && subSegment.endsWith("$") && subSegment.length >= 2) {
              // Rewrite `\$` -> `{\char36}` inside inline math so remark-math does not truncate at `\$`
              const inner = subSegment.slice(1, -1);
              return `$${escapeInlineMathDollars(inner)}$`;
            }
            return subSegment;
          }

          // Plain prose: convert bare Obsidian links and bare LaTeX arrow/operator commands (e.g. `Step 1 \rightarrow Step 2`)
          return convertObsidianNoteLinks(subSegment).replace(
            BARE_PROSE_LATEX_PATTERN,
            (match) => PROSE_LATEX_SYMBOLS[match] ?? match
          );
        })
        .join("");
    })
    .join("");
}

// MdastNode: Minimal structural subset of a Markdown AST (mdast) node used by `remarkSoftBreaks`.
// `value` holds literal string content on `"text"` leaf nodes; `children` holds nested child AST nodes.
interface MdastNode {
  type: string;
  value?: string;
  children?: MdastNode[];
}

/**
 * remarkSoftBreaks: Unified/Remark plugin that turns single soft newlines (`\n`) inside `"text"` nodes
 * into explicit `{ type: "break" }` (`<br />`) nodes at the AST level.
 *
 * Why AST-level breaks instead of CSS `whitespace-pre-wrap`:
 * `mdast-util-to-hast` inserts structural `"\n"` formatting text nodes inside `<ul>`, `<ol>`, and loose
 * `<li>\n<p>...</p>\n</li>` items. Inherited CSS `white-space: pre-wrap` turns those invisible formatting
 * newlines into huge vertical gaps and drops list text onto a new line below its `1.` / `•` marker.
 * Walking mdast `"text"` nodes preserves Shift+Enter line breaks in user messages without touching
 * `"code"`, `"inlineCode"`, `"math"`, `"inlineMath"`, or list container structure.
 */
export function remarkSoftBreaks() {
  const transformNode = (node: MdastNode): void => {
    // Only container nodes with a `children` array can hold nested text nodes
    if (!Array.isArray(node.children)) return;
    const nextChildren: MdastNode[] = [];

    for (const child of node.children) {
      // Only rewrite plain prose `"text"` nodes containing newlines; leave `code`/`math` nodes intact
      if (child.type === "text" && typeof child.value === "string" && child.value.includes("\n")) {
        const parts = child.value.split("\n");
        parts.forEach((part, idx) => {
          if (part) {
            nextChildren.push({ type: "text", value: part });
          }
          // Insert a hard break node between split segments (omitted after the final segment)
          if (idx < parts.length - 1) {
            nextChildren.push({ type: "break" });
          }
        });
      } else {
        transformNode(child);
        nextChildren.push(child);
      }
    }

    node.children = nextChildren;
  };

  // Unified expects a transformer function `(tree: unknown) => void` that mutates the parsed mdast tree in place
  return (tree: unknown): void => {
    if (tree && typeof tree === "object") {
      transformNode(tree as MdastNode);
    }
  };
}

// HTML_BR_ONLY_RE: Matches mdast `"html"` node values containing solely one or more attribute-free `<br>` tags
// (e.g. `<br>`, `<br/>`, `<br />`, `<BR>`, `<br><br>`, or `<br>\n<br/>`). Rejects attribute-bearing tags
// like `<br onclick="...">` or `<br class="x">` so raw HTML stays inert without enabling `rehype-raw`.
const HTML_BR_ONLY_RE = /^(?:\s*<br\s*\/?>\s*)+$/i;
// HTML_BR_TAG_RE: Counts individual `<br>` tags inside a matched `"html"` node value.
const HTML_BR_TAG_RE = /<br\s*\/?>/gi;

/**
 * remarkHtmlBreaks: Unified/Remark plugin that converts attribute-free HTML `<br>` / `<br/>` / `<br />`
 * mdast `"html"` nodes into native `{ type: "break" }` (`<br />`) nodes at the AST level.
 *
 * Why AST-level conversion instead of `rehype-raw`:
 * `react-markdown` v10 disables raw HTML parsing by default to prevent XSS (`dangerouslySetInnerHTML` /
 * arbitrary `<script>` or attribute injection). Without this pass, `remark-parse` emits `{ type: "html" }`
 * nodes that `react-markdown` downgrades into literal `"<br>"` text strings (most visibly inside GFM table
 * cells where multi-line bullets rely on `<br>`). Converting only attribute-free `<br>` nodes yields safe
 * React `<br />` elements while keeping code spans, fenced blocks, escaped `\<br>`, and all other HTML inert.
 */
export function remarkHtmlBreaks() {
  const transformNode = (node: MdastNode): void => {
    // Only container nodes with a `children` array can hold nested `"html"` nodes
    if (!Array.isArray(node.children)) return;
    const nextChildren: MdastNode[] = [];

    for (const child of node.children) {
      // Rewrite only pure `<br>` HTML nodes; recurse into all other containers unchanged
      if (child.type === "html" && typeof child.value === "string" && HTML_BR_ONLY_RE.test(child.value)) {
        const matches = child.value.match(HTML_BR_TAG_RE) ?? [];
        for (let i = 0; i < matches.length; i++) {
          nextChildren.push({ type: "break" });
        }
      } else {
        transformNode(child);
        nextChildren.push(child);
      }
    }

    node.children = nextChildren;
  };

  // Unified expects a transformer function `(tree: unknown) => void` that mutates the parsed mdast tree in place
  return (tree: unknown): void => {
    if (tree && typeof tree === "object") {
      transformNode(tree as MdastNode);
    }
  };
}

// REMARK_PLUGINS: Module-level static Remark plugin array passed to ReactMarkdown.
// Hoisting this outside the component prevents allocating a new array reference on every render,
// preserving ReactMarkdown's internal unified/remark processor cache across re-renders.
// Combines remarkGfm (tables, checklists, strikethrough), remarkMath ($inline$, $$block$$ math),
// and remarkHtmlBreaks (safe `<br>` / `<br/>` line breaks without enabling `rehype-raw`).
const REMARK_PLUGINS: PluggableList = [remarkGfm, remarkMath, remarkHtmlBreaks];

// REMARK_PLUGINS_WITH_BREAKS: Static variant appending `remarkSoftBreaks` for user-authored messages
// where single Shift+Enter newlines should render as visible `<br />` breaks without CSS `whitespace-pre-wrap`.
const REMARK_PLUGINS_WITH_BREAKS: PluggableList = [
  remarkGfm,
  remarkMath,
  remarkHtmlBreaks,
  remarkSoftBreaks,
];

// rehypeKatexQuiet: Wraps `rehype-katex` to suppress KaTeX's unconditional `No character metrics for ...`
// console.warn spam (katex.mjs ignores `strict: false` for missing Unicode/emoji glyph metrics in `\text{...}`).
// Kept lazy (not called at module top level) so test harnesses that stub `rehype-katex` with objects still load cleanly.
export function rehypeKatexQuiet(
  options?: Parameters<typeof rehypeKatex>[0],
  katexPlugin: typeof rehypeKatex = rehypeKatex
): ReturnType<typeof rehypeKatex> {
  const baseTransformer = katexPlugin(options);
  // Preserve `rehype-katex`'s exact `(tree: Root, file: VFile) => undefined` signature for Unified's `.use(...)` typing
  return function quietKatexTransformer(...transformerArgs: Parameters<ReturnType<typeof rehypeKatex>>) {
    const origWarn = console.warn;
    console.warn = (...args: unknown[]) => {
      if (typeof args[0] === "string" && args[0].startsWith("No character metrics for ")) {
        return;
      }
      origWarn.apply(console, args);
    };
    try {
      // `baseTransformer` is a synchronous HAST visitor in `rehype-katex`; restore `console.warn` immediately in `finally`
      return baseTransformer(...transformerArgs);
    } finally {
      console.warn = origWarn;
    }
  };
}

// REHYPE_PLUGINS: Module-level static Rehype plugin array for KaTeX mathematical typesetting
// and lowlight/highlight.js syntax coloring on explicitly language-tagged fenced code blocks (`detect: false`
// prevents mis-highlighting untagged prose/email fences).
const REHYPE_PLUGINS: PluggableList = [
  [rehypeKatexQuiet, { strict: false, throwOnError: false }],
  [rehypeHighlight, { detect: false, plainText: ["text", "txt", "plain"] }],
];

// extractCodeText: Recursively collects plain source text from highlighted `<span class="hljs-*">` React children
function extractCodeText(node: React.ReactNode): string {
  if (typeof node === "string" || typeof node === "number") {
    return String(node);
  }
  if (Array.isArray(node)) {
    return node.map(extractCodeText).join("");
  }
  if (React.isValidElement(node)) {
    return extractCodeText((node.props as { children?: React.ReactNode })?.children);
  }
  return "";
}

// isProseFenceLanguage: Returns true for untagged or plain-text/markdown fences that benefit from soft word-wrapping
function isProseFenceLanguage(lang: string): boolean {
  return !lang || /^(?:text|txt|plain|markdown|md)$/i.test(lang);
}

// ── Client-Side Mermaid Diagram Normalization, Cache & Renderer ──────────────

// isMermaidFenceLanguage: Identifies fenced ` ```mermaid ` (or ` ```mmd `) diagram blocks
export function isMermaidFenceLanguage(lang: string): boolean {
  return /^(?:mermaid|mmd)$/i.test(lang.trim());
}

/**
 * normalizeMermaidSource: Normalizes line endings and converts literal `\n` escape sequences inside
 * diagram labels (e.g. `Node["Line 1\nLine 2\nLine 3"]` commonly emitted by LLMs) into `<br/>` line breaks
 * so Mermaid v11/v12 `htmlLabels` breaks lines cleanly instead of printing literal `\n` text.
 *
 * Safeguards (single-pass alternation):
 * - Consumes Windows drive paths (`C:\nexus\node`), `.venv\...` paths, and escaped `\\n` tokens first
 *   so only genuine `\n` label-break escapes are converted into `<br/>`.
 */
export function normalizeMermaidSource(raw: string): string {
  const trimmed = raw.replace(/\r\n/g, "\n").trim();
  if (!trimmed) return "";
  return trimmed.replace(
    /\b[A-Za-z]:\\[^\s"'`\])]+|\.venv\\[^\s"'`\])]+|\\\\n|\\n/g,
    (match) => (match === "\\n" ? "<br/>" : match)
  );
}

/**
 * healMermaidFlowchartQuotes: Conservative fallback syntax healer for `flowchart` / `graph` diagrams,
 * invoked ONLY when Mermaid's parser rejects the primary normalized definition.
 *
 * Heals two pervasive LLM Mermaid mistakes without touching valid diagrams:
 * 1. Unquoted pipe edge labels containing `[]`, `()`, or `{}` (e.g. `-->|replace X with [SPEC]|`) -> `-->|"..."|`
 * 2. Unquoted rectangular node labels containing `()` (e.g. `E[cancel_event.set()<br/>Flag]`) -> `E["..."]`
 *    (skips cylinder `[(...)]`, subroutine `[[...]]`, and trapezoid `[/.../]`, `[\...\]` shapes).
 */
export function healMermaidFlowchartQuotes(source: string): string {
  if (!/^\s*(?:flowchart|graph)\b/i.test(source)) return source;
  return source
    .split("\n")
    .map((line) => {
      // Leave comments, subgraph headers, and directive statements untouched
      if (/^\s*(?:%%|subgraph\b|end\b|classDef\b|class\b|style\b|linkStyle\b|click\b|direction\b)/i.test(line)) {
        return line;
      }
      // 1. Wrap unquoted |edge labels| containing bracket/paren tokens in double quotes
      let healed = line.replace(
        /(-->|==>|-\.->|<-->|<==>|---|-\.-|--)\s*\|([^|\n"]+)\|/g,
        (full, arrow: string, label: string) => {
          if (!/[[\](){}]/.test(label)) return full;
          const safe = label.trim().replace(/"/g, "#quot;");
          return `${arrow}|"${safe}"|`;
        }
      );
      // 2. Wrap unquoted NodeId[rect labels] containing () parens in double quotes
      healed = healed.replace(
        /\b([A-Za-z0-9_]+)\[([^\]\n"]+)\]/g,
        (full, id: string, inner: string) => {
          const trimmedInner = inner.trim();
          if (/^[([/\\]/.test(trimmedInner) || !/[()]/.test(trimmedInner)) {
            return full;
          }
          return `${id}["${trimmedInner.replace(/"/g, "#quot;")}"]`;
        }
      );
      return healed;
    })
    .join("\n");
}

// MermaidSvgDimensions: Parsed intrinsic coordinate dimensions from a rendered Mermaid `<svg>` tag
export interface MermaidSvgDimensions {
  width: number | null;
  height: number | null;
}

/**
 * extractMermaidSvgDimensions: Extracts intrinsic `viewBox` (or numeric `width`/`height`) pixel dimensions
 * from Mermaid's generated `<svg>` root tag so wide horizontal diagrams (`flowchart LR`, `sequenceDiagram`,
 * `gantt`) can enforce a legible minimum display width instead of shrinking into unreadable 5px text.
 */
export function extractMermaidSvgDimensions(svgMarkup: string): MermaidSvgDimensions {
  const openTagMatch = svgMarkup.match(/<svg\b[^>]*>/i);
  if (!openTagMatch) return { width: null, height: null };
  const tag = openTagMatch[0];

  const viewBoxMatch = tag.match(/\bviewBox=["']\s*([-\d.]+)\s+([-\d.]+)\s+([\d.]+)\s+([\d.]+)\s*["']/i);
  if (viewBoxMatch) {
    const vbWidth = Number.parseFloat(viewBoxMatch[3]);
    const vbHeight = Number.parseFloat(viewBoxMatch[4]);
    return {
      width: Number.isFinite(vbWidth) && vbWidth > 0 ? vbWidth : null,
      height: Number.isFinite(vbHeight) && vbHeight > 0 ? vbHeight : null,
    };
  }

  const wMatch = tag.match(/\bwidth=["']\s*([\d.]+)(?:px)?\s*["']/i);
  const hMatch = tag.match(/\bheight=["']\s*([\d.]+)(?:px)?\s*["']/i);
  const w = wMatch ? Number.parseFloat(wMatch[1]) : NaN;
  const h = hMatch ? Number.parseFloat(hMatch[1]) : NaN;
  return {
    width: Number.isFinite(w) && w > 0 ? w : null,
    height: Number.isFinite(h) && h > 0 ? h : null,
  };
}

/**
 * prepareMermaidSvgMarkup: Strips Mermaid's rigid inline `max-width` style from the root `<svg>` element
 * while keeping `width="100%"` so our outer stage container controls responsive fit and user zoom (`50%–250%`) cleanly.
 */
export function prepareMermaidSvgMarkup(svgMarkup: string): string {
  return svgMarkup.replace(/<svg\b([^>]*)>/i, (fullTag, attrs: string) => {
    const cleanedAttrs = attrs.replace(/\sstyle=["'][^"']*["']/gi, "");
    return `<svg${cleanedAttrs} style="width:100%;height:auto;">`;
  });
}

// CachedMermaidRender: Value stored in the bounded module-level LRU cache (`MERMAID_SVG_CACHE`)
interface CachedMermaidRender {
  svg: string;
  naturalWidth: number | null;
  naturalHeight: number | null;
}

// MERMAID_SVG_CACHE: Bounded LRU map (max 120 diagrams) so revisiting notes, toggling sidebars,
// or switching between Diagram/Code tabs paints synchronously on frame 0 with zero re-layout flicker.
const MERMAID_SVG_CACHE_LIMIT = 120;
const MERMAID_SVG_CACHE = new Map<string, CachedMermaidRender>();

function setCachedMermaidSvg(key: string, value: CachedMermaidRender): void {
  if (MERMAID_SVG_CACHE.has(key)) {
    MERMAID_SVG_CACHE.delete(key);
  } else if (MERMAID_SVG_CACHE.size >= MERMAID_SVG_CACHE_LIMIT) {
    const oldestKey = MERMAID_SVG_CACHE.keys().next().value;
    if (oldestKey !== undefined) {
      MERMAID_SVG_CACHE.delete(oldestKey);
    }
  }
  MERMAID_SVG_CACHE.set(key, value);
}

// MermaidRuntimeModule: Minimal structural interface for the dynamically imported `mermaid` default export
interface MermaidRuntimeModule {
  initialize: (config: Record<string, unknown>) => void;
  render: (id: string, text: string) => Promise<{ svg: string }>;
}

// Singleton lazy-import promise + serial render mutex.
// Why lazy import: Keeps `mermaid` (~1.5 MB of dagre/d3/cytoscape engines) code-split out of initial Next.js bundles
// and avoids SSR `window` evaluation in Node.js test suites.
// Why serial mutex: Mermaid shares internal parser/DOM singleton state; queuing `mermaid.render()` calls sequentially
// prevents style/subgraph cross-contamination when a note mounts multiple diagrams simultaneously.
let mermaidRuntimePromise: Promise<MermaidRuntimeModule> | null = null;
let mermaidRenderMutex: Promise<void> = Promise.resolve();
let mermaidIdSeq = 0;

function loadMermaidRuntime(): Promise<MermaidRuntimeModule> {
  if (!mermaidRuntimePromise) {
    mermaidRuntimePromise = import("mermaid")
      .then((mod) => {
        const instance = mod.default as unknown as MermaidRuntimeModule;
        instance.initialize({
          startOnLoad: false,
          suppressErrorRendering: true,
          securityLevel: "strict",
          htmlLabels: true,
          theme: "base",
          darkMode: true,
          fontFamily: "var(--font-sans), Inter, system-ui, -apple-system, sans-serif",
          themeVariables: {
            darkMode: true,
            background: "#070a14",
            fontSize: "13px",
            primaryColor: "#111a38",
            primaryTextColor: "#e8ecf4",
            primaryBorderColor: "#38bdf8",
            secondaryColor: "#191438",
            secondaryTextColor: "#e8ecf4",
            secondaryBorderColor: "#a78bfa",
            tertiaryColor: "#0c1428",
            tertiaryTextColor: "#cbd5e1",
            tertiaryBorderColor: "#334155",
            lineColor: "#64748b",
            textColor: "#e8ecf4",
            mainBkg: "#111a38",
            nodeBorder: "#38bdf8",
            clusterBkg: "#0a1022",
            clusterBorder: "#265d82",
            defaultLinkColor: "#7dd3fc",
            titleColor: "#f1f5f9",
            edgeLabelBackground: "#0b1122",
            actorBkg: "#111a38",
            actorBorder: "#38bdf8",
            actorTextColor: "#e8ecf4",
            actorLineColor: "#475569",
            signalColor: "#94a3b8",
            signalTextColor: "#e8ecf4",
            labelBoxBkgColor: "#0c1428",
            labelBoxBorderColor: "#38bdf8",
            labelTextColor: "#e8ecf4",
            loopTextColor: "#cbd5e1",
            noteBkgColor: "#1a1535",
            noteBorderColor: "#a78bfa",
            noteTextColor: "#e8ecf4",
            activationBkgColor: "#172554",
            activationBorderColor: "#38bdf8",
            sequenceNumberColor: "#06080f",
            sectionBkgColor: "#0b1124",
            altSectionBkgColor: "#0f172e",
            sectionBkgColor2: "#0f172e",
            taskBkgColor: "#0e3a5d",
            taskBorderColor: "#38bdf8",
            taskTextColor: "#f8fafc",
            taskTextLightColor: "#f8fafc",
            taskTextOutsideColor: "#cbd5e1",
            activeTaskBkgColor: "#2e1f5e",
            activeTaskBorderColor: "#a78bfa",
            doneTaskBkgColor: "#0b3b2e",
            doneTaskBorderColor: "#34d399",
            gridColor: "#1e293b",
            todayLineColor: "#fb7185",
          },
          flowchart: {
            curve: "basis",
            padding: 14,
            useMaxWidth: false,
          },
          sequence: {
            useMaxWidth: false,
            diagramMarginX: 16,
            diagramMarginY: 12,
          },
          gantt: {
            useMaxWidth: false,
          },
        });
        return instance;
      })
      .catch((err) => {
        // Clear cached promise on transient chunk load error so a subsequent mount can retry
        mermaidRuntimePromise = null;
        throw err;
      });
  }
  return mermaidRuntimePromise;
}

// removeOrphanMermaidScratchNodes: Purges any temporary `#<id>` or `#d<id>` scratch element Mermaid may leave on `document.body`
function removeOrphanMermaidScratchNodes(renderId: string): void {
  if (typeof document === "undefined") return;
  for (const candidateId of [renderId, `d${renderId}`]) {
    const stray = document.getElementById(candidateId);
    if (stray && stray.parentElement === document.body) {
      stray.remove();
    }
  }
}

// renderMermaidSerialized: Runs `mermaid.render()` inside the serial promise mutex with automatic flowchart quote-healing fallback
function renderMermaidSerialized(normalizedSource: string): Promise<CachedMermaidRender> {
  const cached = MERMAID_SVG_CACHE.get(normalizedSource);
  if (cached) return Promise.resolve(cached);

  const job = mermaidRenderMutex.then(async () => {
    const hitAfterWait = MERMAID_SVG_CACHE.get(normalizedSource);
    if (hitAfterWait) return hitAfterWait;

    const runtime = await loadMermaidRuntime();
    const attemptRender = async (candidate: string): Promise<string> => {
      const renderId = `nexus-mmd-${++mermaidIdSeq}`;
      try {
        const { svg } = await runtime.render(renderId, candidate);
        return svg;
      } finally {
        removeOrphanMermaidScratchNodes(renderId);
      }
    };

    let rawSvg: string;
    try {
      rawSvg = await attemptRender(normalizedSource);
    } catch (primaryErr) {
      const healed = healMermaidFlowchartQuotes(normalizedSource);
      if (healed === normalizedSource) {
        throw primaryErr;
      }
      rawSvg = await attemptRender(healed);
    }

    const dims = extractMermaidSvgDimensions(rawSvg);
    const prepared: CachedMermaidRender = {
      svg: prepareMermaidSvgMarkup(rawSvg),
      naturalWidth: dims.width,
      naturalHeight: dims.height,
    };
    setCachedMermaidSvg(normalizedSource, prepared);
    return prepared;
  });

  // Advance the mutex chain regardless of individual diagram parse failures so subsequent diagrams never stall
  mermaidRenderMutex = job.then(
    () => undefined,
    () => undefined
  );

  return job;
}

/**
 * computeMermaidStageWidthPx: Computes a legible target pixel width for the SVG stage given its intrinsic
 * `naturalWidth` and user `zoom` multiplier (`0.5`–`2.5`).
 *
 * Why: Wide horizontal diagrams (e.g. a 3-subgraph `flowchart LR` with `naturalWidth = 1850px`) become unreadable
 * (`~5px` text) if forcibly shrunk into a `720px` column, while narrow diagrams (`naturalWidth = 380px`) look
 * bloated if stretched to `100%`. Clamping the 1x baseline width to `[naturalWidth]` for compact charts and
 * `max(760, min(naturalWidth, naturalWidth * 0.78))` for wide charts keeps text crisp with smooth horizontal scroll.
 */
export function computeMermaidStageWidthPx(naturalWidth: number | null, zoom: number): number | null {
  if (!naturalWidth || !Number.isFinite(naturalWidth) || naturalWidth <= 0) return null;
  const baseWidth =
    naturalWidth <= 900
      ? naturalWidth
      : Math.min(naturalWidth, Math.max(760, Math.round(naturalWidth * 0.78)));
  return Math.max(180, Math.round(baseWidth * zoom));
}

/**
 * MermaidBlock: Renders fenced ` ```mermaid ` diagrams into interactive, deep-space-themed vector charts
 * with a `Diagram | Code` view switcher, zoom controls (`−`, reset `%`, `+`), a full-viewport `⤢ Expand`
 * lightbox for wide architecture blueprints, one-click raw Markdown copy, and graceful code fallback on syntax errors.
 */
function MermaidBlock({ rawCode, sourceLine }: { rawCode: string; sourceLine?: string }) {
  const normalizedCode = useMemo(() => normalizeMermaidSource(rawCode), [rawCode]);
  // Keyed async render state avoids synchronous `setState` calls inside `useEffect` (React 19 cascading-render rule)
  // while letting `MERMAID_SVG_CACHE` hits resolve synchronously during the initial render pass.
  const [asyncState, setAsyncState] = useState<{
    key: string;
    result?: CachedMermaidRender;
    error?: string;
  } | null>(null);
  const [viewTab, setViewTab] = useState<"diagram" | "code">("diagram");
  const [zoom, setZoom] = useState<number>(1);
  const [modalZoom, setModalZoom] = useState<number>(1);
  const [isExpandedModal, setIsExpandedModal] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const cachedSync = normalizedCode ? MERMAID_SVG_CACHE.get(normalizedCode) ?? null : null;
  const rendered =
    cachedSync ?? (asyncState?.key === normalizedCode ? asyncState.result ?? null : null);
  const renderError = cachedSync
    ? null
    : asyncState?.key === normalizedCode
    ? asyncState.error ?? null
    : null;

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  // Asynchronously render uncached Mermaid definitions via the serialized runtime mutex
  useEffect(() => {
    if (!normalizedCode || MERMAID_SVG_CACHE.has(normalizedCode)) {
      return;
    }

    let cancelled = false;
    const timer = setTimeout(() => {
      renderMermaidSerialized(normalizedCode)
        .then((res) => {
          if (cancelled) return;
          setAsyncState({ key: normalizedCode, result: res });
        })
        .catch((err: unknown) => {
          if (cancelled) return;
          const msg = err instanceof Error ? err.message : String(err);
          setAsyncState({
            key: normalizedCode,
            error: msg.split("\n")[0]?.slice(0, 180) || "Unable to parse Mermaid diagram",
          });
        });
    }, 0);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [normalizedCode]);

  // Close fullscreen diagram modal on Escape without interfering when closed
  useEffect(() => {
    if (!isExpandedModal) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setIsExpandedModal(false);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isExpandedModal]);

  const handleCopy = useCallback(async () => {
    const ok = await copyTextToClipboard(rawCode);
    if (!ok) return;
    setCopied(true);
    if (copyTimerRef.current) {
      clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 1500);
  }, [rawCode]);

  const stageWidthPx = useMemo(
    () => computeMermaidStageWidthPx(rendered?.naturalWidth ?? null, zoom),
    [rendered?.naturalWidth, zoom]
  );

  const modalStageWidthPx = useMemo(() => {
    const nw = rendered?.naturalWidth ?? null;
    if (!nw || nw <= 0) return null;
    return Math.max(240, Math.round(nw * modalZoom));
  }, [rendered?.naturalWidth, modalZoom]);

  const showSourceFallback = viewTab === "code" || Boolean(renderError && !rendered);

  return (
    <div
      data-source-line={sourceLine}
      data-mermaid-block="true"
      data-mermaid-source={rawCode}
      className="my-3.5 max-w-full"
    >
      <div className="max-w-full rounded-xl bg-[#060913] border border-border-subtle overflow-hidden shadow-inner">
        {/* Header Bar (`data-code-header="true"` excludes toolbar chrome from prose drag-copy) */}
        <div
          data-code-header="true"
          className="flex items-center justify-between gap-2 px-3.5 py-1.5 bg-bg-secondary/75 border-b border-border-subtle/70 select-none flex-wrap"
        >
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center gap-1.5 text-[0.68rem] font-mono uppercase tracking-wider text-accent-cyan">
              <span className="w-1.5 h-1.5 rounded-full bg-accent-cyan/80" aria-hidden="true" />
              <span>Mermaid</span>
            </span>
            {renderError && (
              <span
                title={renderError}
                className="px-1.5 py-0.5 rounded text-[0.65rem] font-mono bg-accent-amber/15 border border-accent-amber/30 text-accent-amber"
              >
                {rendered ? "Live draft" : "Syntax fallback"}
              </span>
            )}
          </div>

          <div className="flex items-center gap-1.5 flex-wrap">
            {/* Diagram / Code View Switcher */}
            <div className="inline-flex items-center rounded-lg bg-bg-primary/70 border border-border-subtle p-0.5 text-[0.68rem] font-mono">
              <button
                type="button"
                onClick={() => setViewTab("diagram")}
                className={`px-2 py-0.5 rounded-md transition-colors cursor-pointer ${
                  viewTab === "diagram"
                    ? "bg-accent-cyan/15 text-accent-cyan font-medium"
                    : "text-text-muted hover:text-text-primary"
                }`}
                title="Show rendered Mermaid diagram"
              >
                Diagram
              </button>
              <button
                type="button"
                onClick={() => setViewTab("code")}
                className={`px-2 py-0.5 rounded-md transition-colors cursor-pointer ${
                  viewTab === "code"
                    ? "bg-accent-cyan/15 text-accent-cyan font-medium"
                    : "text-text-muted hover:text-text-primary"
                }`}
                title="Show raw Mermaid source"
              >
                Code
              </button>
            </div>

            {/* Zoom & Fullscreen Controls (shown when viewing rendered diagram) */}
            {!showSourceFallback && rendered && (
              <>
                <div className="inline-flex items-center rounded-lg bg-bg-primary/70 border border-border-subtle text-[0.68rem] font-mono">
                  <button
                    type="button"
                    onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
                    disabled={zoom <= 0.5}
                    title="Zoom out"
                    aria-label="Zoom out diagram"
                    className="px-1.5 py-0.5 text-text-muted hover:text-text-primary disabled:opacity-35 cursor-pointer disabled:cursor-default"
                  >
                    −
                  </button>
                  <button
                    type="button"
                    onClick={() => setZoom(1)}
                    title="Reset diagram zoom"
                    className="px-1.5 py-0.5 text-text-secondary hover:text-accent-cyan border-x border-border-subtle/70 cursor-pointer tabular-nums"
                  >
                    {Math.round(zoom * 100)}%
                  </button>
                  <button
                    type="button"
                    onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.25).toFixed(2))))}
                    disabled={zoom >= 2.5}
                    title="Zoom in"
                    aria-label="Zoom in diagram"
                    className="px-1.5 py-0.5 text-text-muted hover:text-text-primary disabled:opacity-35 cursor-pointer disabled:cursor-default"
                  >
                    +
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => {
                    setModalZoom(1);
                    setIsExpandedModal(true);
                  }}
                  title="Expand diagram full screen"
                  aria-label="Expand diagram full screen"
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[0.68rem] font-mono text-text-muted hover:text-accent-cyan hover:bg-bg-surface/80 transition-colors cursor-pointer"
                >
                  <span>⤢</span>
                  <span className="hidden sm:inline">Expand</span>
                </button>
              </>
            )}

            {/* Copy Raw Mermaid Source */}
            <button
              type="button"
              onClick={() => void handleCopy()}
              title="Copy Mermaid source"
              aria-label="Copy Mermaid source"
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[0.68rem] font-mono transition-colors cursor-pointer ${
                copied
                  ? "text-emerald-300 bg-emerald-500/15"
                  : "text-text-muted hover:text-text-primary hover:bg-bg-surface/80"
              }`}
            >
              {copied ? "✓ Copied" : "Copy"}
            </button>
          </div>
        </div>

        {/* Body: Rendered Vector Stage, Loading Skeleton, or Raw Source View */}
        {showSourceFallback ? (
          <pre className="max-w-full px-4 py-3 overflow-x-auto text-xs font-mono leading-relaxed text-zinc-200 whitespace-pre">
            <code>{rawCode}</code>
          </pre>
        ) : rendered ? (
          <div className="max-w-full overflow-x-auto px-4 py-5 bg-[radial-gradient(circle_at_top,rgba(56,189,248,0.05),transparent_70%)]">
            <div
              className="nexus-mermaid-stage mx-auto transition-[width] duration-150 ease-out"
              style={stageWidthPx ? { width: `${stageWidthPx}px` } : undefined}
              dangerouslySetInnerHTML={{ __html: rendered.svg }}
            />
          </div>
        ) : (
          <div className="px-4 py-8 flex items-center justify-center gap-2.5 text-xs font-mono text-text-muted">
            <span className="w-4 h-4 border-2 border-accent-cyan/30 border-t-accent-cyan rounded-full animate-spin" />
            <span>Rendering diagram...</span>
          </div>
        )}
      </div>

      {/* Fullscreen Lightbox Modal for inspecting wide architecture flowcharts & sequence diagrams */}
      {isExpandedModal && rendered && (
        <div
          data-code-header="true"
          role="dialog"
          aria-modal="true"
          aria-label="Expanded Mermaid diagram"
          onClick={() => setIsExpandedModal(false)}
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-md flex flex-col p-3 sm:p-6"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex-1 flex flex-col rounded-2xl border border-border-accent/40 bg-[#060913] shadow-2xl overflow-hidden"
          >
            <div className="flex items-center justify-between gap-3 px-4 py-2.5 bg-bg-secondary/90 border-b border-border-subtle select-none flex-wrap">
              <div className="flex items-center gap-2 text-xs font-mono text-accent-cyan uppercase tracking-wider">
                <span className="w-2 h-2 rounded-full bg-accent-cyan" />
                <span>Mermaid Architecture View</span>
              </div>

              <div className="flex items-center gap-2">
                <div className="inline-flex items-center rounded-lg bg-bg-primary/80 border border-border-subtle text-xs font-mono">
                  <button
                    type="button"
                    onClick={() => setModalZoom((z) => Math.max(0.4, Number((z - 0.2).toFixed(2))))}
                    disabled={modalZoom <= 0.4}
                    className="px-2.5 py-1 text-text-muted hover:text-text-primary disabled:opacity-35 cursor-pointer"
                    title="Zoom out"
                  >
                    −
                  </button>
                  <button
                    type="button"
                    onClick={() => setModalZoom(1)}
                    className="px-2.5 py-1 text-text-secondary hover:text-accent-cyan border-x border-border-subtle cursor-pointer tabular-nums"
                    title="Reset to 100% native size"
                  >
                    {Math.round(modalZoom * 100)}%
                  </button>
                  <button
                    type="button"
                    onClick={() => setModalZoom((z) => Math.min(3, Number((z + 0.2).toFixed(2))))}
                    disabled={modalZoom >= 3}
                    className="px-2.5 py-1 text-text-muted hover:text-text-primary disabled:opacity-35 cursor-pointer"
                    title="Zoom in"
                  >
                    +
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => void handleCopy()}
                  className={`px-2.5 py-1 rounded-lg border border-border-subtle text-xs font-mono transition-colors cursor-pointer ${
                    copied
                      ? "text-emerald-300 bg-emerald-500/15 border-emerald-500/30"
                      : "bg-bg-surface text-text-secondary hover:text-text-primary"
                  }`}
                >
                  {copied ? "✓ Copied" : "Copy Source"}
                </button>

                <button
                  type="button"
                  onClick={() => setIsExpandedModal(false)}
                  className="px-2.5 py-1 rounded-lg border border-border-subtle bg-bg-surface text-xs font-mono text-text-secondary hover:text-accent-rose hover:border-accent-rose/40 transition-colors cursor-pointer"
                  title="Close expanded view (Esc)"
                >
                  ✕ Close
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-auto p-6 flex items-start justify-center bg-[radial-gradient(circle_at_center,rgba(56,189,248,0.06),transparent_75%)]">
              <div
                className="nexus-mermaid-stage my-auto transition-[width] duration-150 ease-out"
                style={modalStageWidthPx ? { width: `${modalStageWidthPx}px` } : undefined}
                dangerouslySetInnerHTML={{ __html: rendered.svg }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * CodeBlock: Renders fenced `<pre><code>` blocks with a compact language badge + one-click Copy header bar.
 * Keeps the header outside `<pre>` with `data-code-header="true"` so selection copy excludes UI chrome,
 * and hosts `data-source-line` on an outer wrapper outside `overflow-hidden` so line-number badges never clip.
 */
function CodeBlock({ children, sourceLine }: { children: React.ReactNode; sourceLine?: string }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
      }
    };
  }, []);

  // Inspect the child `<code>` element's `language-*` class to drive header labeling and line-wrapping policy
  const childArray = React.Children.toArray(children);
  const codeChild = childArray.find((c) => React.isValidElement(c)) as
    | React.ReactElement<{ className?: string; children?: React.ReactNode }>
    | undefined;
  const codeClass = codeChild?.props?.className ?? "";
  const langMatch = codeClass.match(/language-([a-zA-Z0-9_+-]+)/);
  const rawLang = langMatch ? langMatch[1] : "";
  const isMermaid = isMermaidFenceLanguage(rawLang);
  const displayLang = rawLang || "code";
  const isProseCode = isProseFenceLanguage(rawLang);

  const handleCopy = useCallback(async () => {
    const rawCode = extractCodeText(codeChild?.props?.children ?? children).replace(/\n+$/, "");
    const ok = await copyTextToClipboard(rawCode);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current) {
      clearTimeout(timerRef.current);
    }
    timerRef.current = setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1500);
  }, [codeChild, children]);

  // Delegate ` ```mermaid ` / ` ```mmd ` fenced blocks to the interactive client-side SVG diagram renderer
  if (isMermaid) {
    const rawCodeText = extractCodeText(codeChild?.props?.children ?? children).replace(/\n+$/, "");
    return <MermaidBlock rawCode={rawCodeText} sourceLine={sourceLine} />;
  }

  return (
    <div data-source-line={sourceLine} className="my-3.5 max-w-full">
      <div className="max-w-full rounded-xl bg-[#05070e] border border-border-subtle overflow-hidden shadow-inner">
        <div
          data-code-header="true"
          className="flex items-center justify-between gap-2 px-3.5 py-1.5 bg-bg-secondary/75 border-b border-border-subtle/70 select-none"
        >
          <span className="text-[0.68rem] font-mono uppercase tracking-wider text-text-secondary">
            {displayLang}
          </span>
          <button
            type="button"
            onClick={() => void handleCopy()}
            title="Copy code block"
            aria-label="Copy code block"
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[0.68rem] font-mono transition-colors cursor-pointer ${
              copied
                ? "text-emerald-300 bg-emerald-500/15"
                : "text-text-muted hover:text-text-primary hover:bg-bg-tertiary/70"
            }`}
          >
            {copied ? "✓ Copied" : "Copy"}
          </button>
        </div>
        <pre
          className={`max-w-full px-4 py-3 overflow-x-auto text-xs font-mono leading-relaxed text-zinc-200 ${
            isProseCode ? "whitespace-pre-wrap break-words" : "whitespace-pre"
          }`}
        >
          {children}
        </pre>
      </div>
    </div>
  );
}

// getSourceLineAttr: Safely extracts the `data-source-line` string injected by `rehypeSourceLines`
// from ReactMarkdown's component prop bag so custom renderers forward gutter line attributes cleanly.
function getSourceLineAttr(props: unknown): string | undefined {
  if (!props || typeof props !== "object") return undefined;
  const val = (props as Record<string, unknown>)["data-source-line"];
  return typeof val === "string" ? val : undefined;
}

// MARKDOWN_COMPONENTS: Module-level static custom element renderer map for ReactMarkdown.
// Keeping this object reference stable avoids tearing down and remounting DOM subtrees when parent components re-render.
export const MARKDOWN_COMPONENTS: Components = {
  h1: ({ children, ...props }) => (
    <h1
      data-source-line={getSourceLineAttr(props)}
      className="text-xl md:text-2xl font-bold tracking-tight text-text-primary mt-6 mb-3 pb-2 border-b border-border-subtle first:mt-0"
    >
      {children}
    </h1>
  ),
  h2: ({ children, ...props }) => (
    <h2
      data-source-line={getSourceLineAttr(props)}
      className="text-lg md:text-xl font-semibold tracking-tight text-accent-cyan mt-5 mb-2 pb-1.5 border-b border-border-subtle/60 first:mt-0"
    >
      {children}
    </h2>
  ),
  h3: ({ children, ...props }) => (
    <h3
      data-source-line={getSourceLineAttr(props)}
      className="text-base font-semibold text-accent-violet mt-4 mb-1.5 first:mt-0"
    >
      {children}
    </h3>
  ),
  h4: ({ children, ...props }) => (
    <h4
      data-source-line={getSourceLineAttr(props)}
      className="text-xs font-semibold uppercase tracking-wider text-text-secondary mt-3 mb-1"
    >
      {children}
    </h4>
  ),
  p: ({ children, ...props }) => (
    <p data-source-line={getSourceLineAttr(props)} className="leading-relaxed last:mb-0">
      {children}
    </p>
  ),
  ul: ({ children }) => (
    // `whitespace-normal` shields list containers from any ancestor `whitespace-pre*` class;
    // nested `ul` descendants step through disc -> circle -> square markers with tighter vertical spacing.
    <ul className="list-disc pl-5 space-y-2 my-2 first:mt-0 last:mb-0 whitespace-normal marker:text-accent-cyan/75 [&_ul]:list-[circle] [&_ul]:mt-1.5 [&_ul]:mb-0 [&_ul]:space-y-1 [&_ul]:marker:text-accent-cyan/55 [&_ul_ul]:list-[square] [&_ol]:mt-1.5 [&_ol]:mb-0 [&_ol]:space-y-1">
      {children}
    </ul>
  ),
  ol: ({ children, start }) => (
    // Forward `start` so ordered lists beginning above 1 render accurately; keep body text `font-normal`
    // while giving only the `::marker` ordinal `font-semibold` and `tabular-nums` alignment.
    <ol
      start={start}
      className="list-decimal pl-6 space-y-2 my-2 first:mt-0 last:mb-0 font-normal whitespace-normal marker:text-accent-cyan/90 marker:font-semibold marker:tabular-nums [&_ul]:mt-1.5 [&_ul]:mb-0 [&_ul]:space-y-1 [&_ol]:mt-1.5 [&_ol]:mb-0 [&_ol]:space-y-1"
    >
      {children}
    </ol>
  ),
  li: ({ children, className, ...props }) => {
    // If remark-gfm parsed a task checkbox item, remove the bullet styling and position the checkbox
    // in the parent list's `pl-5` gutter relative to `<li class="relative">` instead of `display: flex`.
    // Why: `flex` on `<li>` turns every inline text node, `<strong>`, `<code>`, and `<VaultNotePill>`
    // into a separate side-by-side column (and breaks loose multi-paragraph or nested sublists).
    // Note: `[&>p+p]:mt-2` spaces subsequent paragraphs inside loose items without shifting a leading `<p>`
    // downward relative to an absolutely positioned task `<input type="checkbox">` (as `space-y-*` would).
    const isTask = Boolean(className?.includes("task-list-item"));
    return (
      <li
        data-source-line={getSourceLineAttr(props)}
        className={`leading-relaxed text-text-primary/95 pl-1 whitespace-normal [&>p+p]:mt-2 ${isTask ? "list-none relative" : ""}`}
      >
        {children}
      </li>
    );
  },
  strong: ({ children }) => <strong className="font-semibold text-white">{children}</strong>,
  em: ({ children }) => <em className="italic text-text-secondary">{children}</em>,
  hr: () => <hr className="my-4 border-border-subtle" />,
  blockquote: ({ children, ...props }) => (
    <ObsidianCallout sourceLine={getSourceLineAttr(props)}>{children}</ObsidianCallout>
  ),
  a: ({ href, children }) => {
    // 1. Render Obsidian `[[Wiki-Links]]` preprocessed into `#wikilink:` as styled Vault note pills
    if (href?.startsWith("#wikilink:")) {
      const target = decodeURIComponent(href.replace("#wikilink:", ""));
      return <VaultNotePill target={target}>{children}</VaultNotePill>;
    }

    // 2. Intercept deep-links to `/vault?note=...` so they share unified VaultNotePill presentation and tab handling
    if (href?.startsWith("/vault?note=") || href?.startsWith("vault?note=")) {
      const match = href.match(/[?&]note=([^&#]+)/);
      if (match) {
        const target = decodeURIComponent(match[1]);
        return <VaultNotePill target={target}>{children}</VaultNotePill>;
      }
    }

    // 3. Intercept relative Markdown links to Vault notes (e.g. `[Log](Vault/6. Engineering/Log.md)` or `[Plan](Plan.md)`)
    //    that would otherwise resolve to broken `/chat/*.md` 404 paths in the browser
    if (
      href &&
      !href.startsWith("http://") &&
      !href.startsWith("https://") &&
      !href.startsWith("mailto:") &&
      !href.startsWith("#") &&
      /\.md(?:#[^#]*)?$/i.test(href)
    ) {
      // Strip leading "Vault/", "/Vault/", or "./" prefixes to extract the clean relative vault path
      const cleanPath = href.replace(/^(\/?Vault\/|\.\/)/i, "");
      return <VaultNotePill target={cleanPath}>{children}</VaultNotePill>;
    }

    // 4. Standard external links render with target="_blank" and rel="noopener noreferrer" for isolated tab security
    return (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        className="text-accent-cyan underline decoration-accent-cyan/40 underline-offset-2 hover:decoration-accent-cyan transition-colors"
      >
        {children}
      </a>
    );
  },
  pre: ({ children, ...props }) => <CodeBlock sourceLine={getSourceLineAttr(props)}>{children}</CodeBlock>,
  code: ({ className, children }) => {
    // Inline code vs fenced code block detection:
    // - `language-*` or `hljs` denotes a fenced block (` ```markdown `, ` ```python `).
    // - CommonMark converts line endings in inline code spans to spaces, so `\n` inside `<code>`
    //   identifies an untagged fenced/indented block (` ``` `) rather than an inline code pill.
    const isBlock =
      Boolean(className?.includes("language-")) ||
      Boolean(className?.includes("hljs")) ||
      (typeof children === "string" && children.includes("\n"));
    if (isBlock) {
      const langMatch = className?.match(/language-([a-zA-Z0-9_+-]+)/);
      const isProseCode = isProseFenceLanguage(langMatch ? langMatch[1] : "");
      return (
        <code
          className={`${className ?? ""} block font-mono text-xs ${
            isProseCode ? "whitespace-pre-wrap break-words" : "whitespace-pre"
          }`.trim()}
        >
          {children}
        </code>
      );
    }

    // Defense-in-depth: if any #wikilink: escaped pre-processing inside an inline code span,
    // unpack and render it as a styled VaultNotePill rather than leaking raw markdown syntax
    if (typeof children === "string" && children.includes("#wikilink:")) {
      const parts = children.split(/(\[[^\]]+\]\(#wikilink:[^)]+\))/g);
      if (parts.length > 1) {
        return (
          <>
            {parts.map((part, i) => {
              const match = part.match(/^\[(.*?)\]\(#wikilink:(.*?)\)$/);
              if (match) {
                const display = match[1];
                const target = decodeURIComponent(match[2]);
                return (
                  <VaultNotePill key={i} target={target}>
                    {display}
                  </VaultNotePill>
                );
              }
              if (!part) return null;
              return (
                <code key={i} className="inline-block max-w-full break-words px-1.5 py-0.5 mx-0.5 my-0.5 rounded-md bg-bg-secondary/95 border border-white/15 font-mono text-[0.78rem] text-accent-cyan align-baseline">
                  {part}
                </code>
              );
            })}
          </>
        );
      }
    }

    return (
      <code className="inline-block max-w-full break-words px-1.5 py-0.5 mx-0.5 my-0.5 rounded-md bg-bg-secondary/95 border border-white/15 font-mono text-[0.78rem] text-accent-cyan align-baseline">
        {children}
      </code>
    );
  },
  table: ({ children, ...props }) => (
    // Host `data-source-line` outside `overflow-x-auto` so the left gutter pseudo-element is never clipped by horizontal scrolling
    <div data-source-line={getSourceLineAttr(props)} className="my-4">
      <div className="overflow-x-auto rounded-xl border border-border-subtle shadow-md">
        <table className="w-full text-left border-collapse text-xs">{children}</table>
      </div>
    </div>
  ),
  thead: ({ children }) => <thead className="bg-bg-secondary/90 text-text-secondary border-b border-border-subtle font-semibold">{children}</thead>,
  th: ({ children }) => <th className="px-3.5 py-2.5 font-semibold text-text-primary">{children}</th>,
  td: ({ children }) => <td className="px-3.5 py-2.5 border-t border-border-subtle/50">{children}</td>,
  del: ({ className, children }) =>
    // Inline diff deletions injected by `rehypeInlineDiff` carry `diff-inline-del` so they get rose chip styling
    // without overriding standard GFM `~~strikethrough~~` prose (`<del>` with no `diff-inline-del` class).
    className?.includes("diff-inline-del") ? (
      <del className="bg-accent-rose/25 text-rose-200 border-b border-accent-rose/60 decoration-accent-rose/85 line-through rounded-xs px-0.5 mx-[0.5px]">
        {children}
      </del>
    ) : (
      <del className="text-text-muted line-through">{children}</del>
    ),
  ins: ({ className, children }) =>
    className?.includes("diff-inline-ins") ? (
      <ins className="bg-accent-emerald/25 text-emerald-100 border-b border-accent-emerald/75 no-underline rounded-xs px-0.5 mx-[0.5px] font-medium">
        {children}
      </ins>
    ) : (
      <ins>{children}</ins>
    ),
  input: ({ checked, type }) => {
    if (type === "checkbox") {
      // Positioned in the parent `ul`/`ol` `pl-5` (1.25rem) left gutter relative to `<li class="relative">`
      // so wrapped text aligns cleanly at the hanging margin without turning `<li>` into a flex row.
      return (
        <input
          type="checkbox"
          checked={checked}
          readOnly
          className="absolute -left-[1.2rem] top-[0.32em] h-3.5 w-3.5 rounded border-border-subtle bg-bg-secondary accent-cyan-400 cursor-default"
        />
      );
    }
    return <input type={type} readOnly />;
  },
};

// MarkdownMessageProps: Input parameters for the Markdown renderer
// - content: raw or preprocessed markdown document string
// - onWikiLinkClick: optional callback for in-place Vault note switching
// - className: optional container styling overrides
// - openInNewTab: optional boolean specifying whether note links open in a new browser tab (defaults to true when onWikiLinkClick is omitted)
// - preserveLineBreaks: optional boolean converting single prose newlines (`\n`) into `<br />` via `remarkSoftBreaks`
// - autoDetectCodeBlocks: optional boolean enabling heuristic auto-fencing of raw unfenced code in user messages
// - extraRehypePlugins: optional extra Rehype plugins (e.g. `rehypeInlineDiff` in RenderedMarkdownDiff)
// - showLineNumbers: optional boolean rendering a source-line gutter along Preview block elements
// - lineNumberOffset: optional integer added to block start lines (e.g. `bodyStartLine - 1` for collapsed YAML frontmatter)
export interface MarkdownMessageProps {
  content: string;                            // Raw or preprocessed markdown document string
  onWikiLinkClick?: (target: string) => void; // Optional callback for in-place Vault note switching
  className?: string;                         // Optional container styling overrides
  openInNewTab?: boolean;                     // Optional override: whether note links open in a new browser tab
  preserveLineBreaks?: boolean;               // Optional override: render single `\n` soft breaks as `<br />`
  autoDetectCodeBlocks?: boolean;             // Optional override: auto-fence unfenced user-pasted code blocks
  extraRehypePlugins?: PluggableList;         // Optional extra Rehype plugins (e.g. `rehypeInlineDiff` in RenderedMarkdownDiff)
  showLineNumbers?: boolean;                  // Optional override: render source-line gutter numbers next to Preview blocks
  lineNumberOffset?: number;                  // Optional offset added to HAST start lines (defaults to 0)
}

// ── Clipboard List-Marker Preservation ───────────────────────────────────────

// BLOCK_TAGS: Block-level HTML elements that introduce line breaks when serializing a copied DOM fragment to plain text
const BLOCK_TAGS = new Set([
  "P",
  "H1",
  "H2",
  "H3",
  "H4",
  "H5",
  "H6",
  "BLOCKQUOTE",
  "DIV",
  "TABLE",
  "THEAD",
  "TBODY",
  "SECTION",
  "ARTICLE",
]);

/**
 * getListItemCopyPrefix: Computes the plain-text marker (`1. `, `- `, `- [x] `, plus 2-space nesting indent)
 * for a rendered `<li>` element using its live DOM ancestry and `<ol start>` offset.
 *
 * Why: Browsers render `list-decimal` and `list-disc` via CSS `::marker` pseudo-elements, which are excluded
 * from `window.getSelection().toString()` when the user copies text with Ctrl+C.
 */
export function getListItemCopyPrefix(li: HTMLElement, root: HTMLElement): string {
  // Count ancestor <ul>/<ol> containers between this item's parent list and the MarkdownMessage root
  let depth = 0;
  let cursor = li.parentElement?.parentElement ?? null;
  while (cursor && cursor !== root) {
    if (cursor.tagName === "UL" || cursor.tagName === "OL") {
      depth++;
    }
    cursor = cursor.parentElement;
  }
  const indent = "  ".repeat(depth);

  // Detect GFM task-list checkbox inside the item (either direct child or wrapped in a loose <p>)
  const checkbox = li.querySelector(
    ':scope > input[type="checkbox"], :scope > p > input[type="checkbox"]'
  ) as HTMLInputElement | null;
  const taskTag = checkbox ? `[${checkbox.checked ? "x" : " "}] ` : "";

  const parent = li.parentElement;
  if (parent?.tagName === "OL") {
    const rawStart = (parent as HTMLOListElement).start;
    const startNum = Number.isFinite(rawStart) ? rawStart : 1;
    // Count 0-based position among direct <li> siblings so partial selections preserve exact numbering
    const listItems = Array.from(parent.children).filter((child) => child.tagName === "LI");
    const itemIndex = Math.max(0, listItems.indexOf(li));
    return `${indent}${startNum + itemIndex}. ${taskTag}`;
  }

  return `${indent}- ${taskTag}`;
}

/**
 * serializeFragmentToPlainText: Converts a cloned `Range` `DocumentFragment` into clean plain text
 * while preserving `data-copy-prefix` markers on `<li>` elements, table tabs, code blocks, and KaTeX math.
 */
export function serializeFragmentToPlainText(node: Node): string {
  const serializeChildren = (parent: Node): string =>
    Array.from(parent.childNodes).map(serializeNode).join("");

  const serializeBlockChildren = (parent: Node): string => {
    const parts: string[] = [];
    for (const child of Array.from(parent.childNodes)) {
      const text = serializeNode(child);
      if (!text) continue;
      parts.push(text);
    }
    return parts.join("");
  };

  const serializeNode = (current: Node): string => {
    // Text node (nodeType === 3)
    if (current.nodeType === 3) {
      const value = current.nodeValue ?? "";
      // mdast-util-to-hast emits a formatting "\n" text node right after `<br>` (`break` node);
      // strip that single leading newline so clipboard copy does not turn `<br />\n` into a blank line.
      const prev = (current as Node & { previousSibling?: Node | null }).previousSibling;
      if (prev && prev.nodeType === 1 && (prev as HTMLElement).tagName === "BR" && value.startsWith("\n")) {
        return value.slice(1);
      }
      return value;
    }

    // DocumentFragment (nodeType === 11)
    if (current.nodeType === 11) {
      return serializeBlockChildren(current).replace(/\n{3,}/g, "\n\n").trim();
    }

    // Ignore comments and non-element nodes
    if (current.nodeType !== 1) {
      return "";
    }

    const el = current as HTMLElement;
    const tag = el.tagName;

    // Skip KaTeX's hidden MathML subtree so math expressions are not duplicated alongside `.katex-html`
    if (el.classList?.contains("katex-mathml")) {
      return "";
    }
    // Skip CodeBlock header UI chrome (`python` badge + `Copy` button) when drag-selecting across code blocks
    if (el.dataset?.codeHeader === "true") {
      return "";
    }
    // Serialize rendered Mermaid diagram cards back into clean fenced ```mermaid source instead of SVG <style> CSS rules
    if (el.dataset?.mermaidBlock === "true") {
      const mermaidSrc = (el.dataset.mermaidSource ?? "").replace(/\n+$/, "");
      return mermaidSrc ? `\n\`\`\`mermaid\n${mermaidSrc}\n\`\`\`\n\n` : "";
    }
    // Skip checkbox inputs because their `[ ]` / `[x]` state is already emitted in `data-copy-prefix`
    if (tag === "INPUT" && (el as HTMLInputElement).type === "checkbox") {
      return "";
    }
    if (tag === "BR") {
      return "\n";
    }
    if (tag === "HR") {
      return "\n---\n";
    }
    if (tag === "PRE") {
      const codeText = (el.textContent ?? "").replace(/\n+$/, "");
      return `\n${codeText}\n\n`;
    }
    if (tag === "TR") {
      const cells = Array.from(el.children)
        .filter((c) => c.tagName === "TH" || c.tagName === "TD")
        .map((c) => serializeChildren(c).trim());
      return cells.join("\t") + "\n";
    }
    if (tag === "UL" || tag === "OL") {
      const items = Array.from(el.children)
        .map((child) => serializeNode(child))
        .filter((s) => s.length > 0);
      return items.join("\n") + "\n\n";
    }
    if (tag === "LI") {
      const prefix = el.dataset?.copyPrefix ?? "";
      // Separate inline/paragraph content from nested sublists so nested items start on their own line
      const chunks: string[] = [];
      for (const child of Array.from(el.childNodes)) {
        const isNestedList =
          child.nodeType === 1 &&
          ((child as HTMLElement).tagName === "UL" || (child as HTMLElement).tagName === "OL");
        const chunk = serializeNode(child);
        if (!chunk) continue;
        if (isNestedList) {
          const prev = chunks[chunks.length - 1] ?? "";
          if (prev && !prev.endsWith("\n")) {
            chunks.push("\n");
          }
          chunks.push(chunk.replace(/\n+$/, ""));
        } else {
          chunks.push(chunk);
        }
      }
      const body = chunks.join("").replace(/^[ \n]+/, "").replace(/\n+$/, "");
      return `${prefix}${body}`;
    }

    const inner = serializeChildren(el);
    if (BLOCK_TAGS.has(tag)) {
      const trimmed = inner.replace(/^\n+|\n+$/g, "");
      return trimmed ? `${trimmed}\n\n` : "";
    }
    return inner;
  };

  return serializeNode(node).replace(/\n{3,}/g, "\n\n").trim();
}

// mountedMarkdownCount: Tracks mounted MarkdownMessage instances so a single document-level `copy` listener
// is active whenever rendered Markdown is on screen (and cleanly removed when none remain).
let mountedMarkdownCount = 0;

// handleDocumentMarkdownCopy: Intercepts `copy` events when the selection intersects one or more
// `[data-markdown-root="true"]` containers and includes the start of one or more list items (`<li>`),
// injecting `1. ` / `- ` / `- [x] ` markers into `text/plain`.
// Why document-level: Users frequently start drag-selecting in parent message padding/headers outside the
// MarkdownMessage `<div>`, which would bypass an `onCopy` handler attached only to the inner `<div>`.
function handleDocumentMarkdownCopy(e: ClipboardEvent): void {
  if (e.defaultPrevented || !e.clipboardData) return;

  const activeTag = document.activeElement?.tagName;
  if (activeTag === "INPUT" || activeTag === "TEXTAREA") return;

  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return;

  const range = selection.getRangeAt(0);
  const intersectingRoots = Array.from(
    document.querySelectorAll<HTMLElement>('[data-markdown-root="true"]')
  ).filter((root) => range.intersectsNode(root));
  if (intersectingRoots.length === 0) return;

  const prefixedLis: Array<{ li: HTMLElement; prefix: string }> = [];

  for (const root of intersectingRoots) {
    const intersectingLis = Array.from(root.querySelectorAll("li")).filter((li) =>
      range.intersectsNode(li)
    );

    for (const li of intersectingLis) {
      // Skip items where the selection ends right at offset 0 (boundary touch with 0 selected chars)
      if (li.contains(range.endContainer)) {
        const endCheck = document.createRange();
        endCheck.setStart(li, 0);
        endCheck.setEnd(range.endContainer, range.endOffset);
        if (endCheck.toString().length === 0) {
          continue;
        }
      }

      // Skip prepending a marker if the user started selecting mid-way through this item's text
      if (li.contains(range.startContainer)) {
        const startCheck = document.createRange();
        startCheck.setStart(li, 0);
        startCheck.setEnd(range.startContainer, range.startOffset);
        if (startCheck.toString().trim().length > 0) {
          continue;
        }
      }

      prefixedLis.push({ li, prefix: getListItemCopyPrefix(li, root) });
    }
  }

  // Let native browser copy handle prose or mid-item partial selections (e.g. copying a single word inside a bullet)
  if (prefixedLis.length === 0) return;

  // Tag live <li> elements temporarily so `range.cloneContents()` inherits exact <ol start> numbers & nesting depth
  for (const { li, prefix } of prefixedLis) {
    li.dataset.copyPrefix = prefix;
  }

  let fragment: DocumentFragment;
  try {
    fragment = range.cloneContents();
  } finally {
    for (const { li } of prefixedLis) {
      delete li.dataset.copyPrefix;
    }
  }

  let plainText = serializeFragmentToPlainText(fragment);
  // If the user selected a single <li> from start to end, `commonAncestorContainer` may be a child text node
  // so `<li>` itself is not in `fragment`; prepend its computed prefix directly.
  if (prefixedLis.length === 1 && !fragment.querySelector("li[data-copy-prefix]")) {
    plainText = `${prefixedLis[0].prefix}${plainText}`;
  }

  const htmlContainer = document.createElement("div");
  htmlContainer.appendChild(fragment.cloneNode(true));
  htmlContainer.querySelectorAll("li[data-copy-prefix]").forEach((el) => {
    el.removeAttribute("data-copy-prefix");
  });

  e.clipboardData.setData("text/plain", plainText);
  e.clipboardData.setData("text/html", htmlContainer.innerHTML);
  e.preventDefault();
}

// MarkdownMessage: Memoized component that preprocesses Obsidian syntax and renders GFM Markdown.
// Wrapped in `React.memo` so historical message bubbles skip AST parsing when sibling or parent state changes.
const MarkdownMessage = memo(function MarkdownMessage({
  content,
  onWikiLinkClick,
  className = "",
  openInNewTab = true,
  preserveLineBreaks = false,
  autoDetectCodeBlocks = false,
  extraRehypePlugins,
  showLineNumbers = false,
  lineNumberOffset = 0,
}: MarkdownMessageProps) {
  useEffect(() => {
    mountedMarkdownCount++;
    if (mountedMarkdownCount === 1) {
      document.addEventListener("copy", handleDocumentMarkdownCopy);
    }
    return () => {
      mountedMarkdownCount = Math.max(0, mountedMarkdownCount - 1);
      if (mountedMarkdownCount === 0) {
        document.removeEventListener("copy", handleDocumentMarkdownCopy);
      }
    };
  }, []);

  // Memoize regex preprocessing so string splitting and replacements only run when `content` or `autoDetectCodeBlocks` mutates
  const formatted = useMemo(
    () => preprocessObsidianMarkdown(content, { autoDetectCodeBlocks }),
    [content, autoDetectCodeBlocks]
  );

  // Combine static REHYPE_PLUGINS with any caller-supplied AST passes and optional `rehypeSourceLines` gutter annotator
  const effectiveRehypePlugins = useMemo<PluggableList>(() => {
    const hasExtra = Boolean(extraRehypePlugins && extraRehypePlugins.length > 0);
    if (!hasExtra && !showLineNumbers) {
      return REHYPE_PLUGINS;
    }
    const plugins: PluggableList = [...REHYPE_PLUGINS];
    if (hasExtra && extraRehypePlugins) {
      plugins.push(...extraRehypePlugins);
    }
    if (showLineNumbers) {
      plugins.push([rehypeSourceLines, { lineOffset: lineNumberOffset }]);
    }
    return plugins;
  }, [extraRehypePlugins, showLineNumbers, lineNumberOffset]);

  // Memoize context configuration so child pills avoid re-rendering unless the navigation handler or tab policy changes
  const wikiLinkConfig = useMemo<WikiLinkConfig>(
    () => ({ onWikiLinkClick, openInNewTab }),
    [onWikiLinkClick, openInNewTab]
  );

  return (
    <WikiLinkContext.Provider value={wikiLinkConfig}>
      <div
        data-markdown-root="true"
        data-show-line-numbers={showLineNumbers ? "true" : undefined}
        className={`min-w-0 max-w-full space-y-3 text-sm leading-relaxed text-text-primary break-words ${className}`}
      >
        <ReactMarkdown
          remarkPlugins={preserveLineBreaks ? REMARK_PLUGINS_WITH_BREAKS : REMARK_PLUGINS}
          rehypePlugins={effectiveRehypePlugins}
          components={MARKDOWN_COMPONENTS}
        >
          {formatted}
        </ReactMarkdown>
      </div>
    </WikiLinkContext.Provider>
  );
});

export default MarkdownMessage;
