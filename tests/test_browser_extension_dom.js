/**
 * test_browser_extension_dom.js — Node.js DOM simulation test for the Nexus Browser Bridge.
 *
 * Dynamically extracts `extractTabMarkdownReadOnly` from `background.js` and tests:
 * 1. LinkedIn expanded chat bubbles extraction into `## Active Chat & Floating Overlays`
 * 2. Message sequence, sender, timestamp, and link formatting
 * 3. Minimized bubble exclusion
 * 4. Cookie consent dialog exclusion
 * 5. Clean page extraction without overlays
 */

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const extDir = path.resolve(__dirname, "../src/nexus/shared_tools/browser_extension");
const bgPath = path.join(extDir, "background.js");
const domExtractorPath = path.join(extDir, "dom_extractor.js");
const tabActionsPath = path.join(extDir, "tab_actions.js");
const formFillerPath = path.join(extDir, "form_filler.js");

for (const reqFile of [bgPath, domExtractorPath, tabActionsPath, formFillerPath]) {
  if (!fs.existsSync(reqFile)) {
    console.error("Browser extension file not found at " + reqFile);
    process.exit(1);
  }
}

const { extractTabMarkdownReadOnly } = require(domExtractorPath);
const {
  checkSpaDomReadyInFrame,
  clickElementByRefInFrame,
  installClickPopupTrackerInMainWorld,
  drainClickPopupTrackerInMainWorld,
  hoverElementByRefInFrame,
  scrollTabViewportInFrame,
  renderSetOfMarkOverlayInFrame,
  removeSetOfMarkOverlayInFrame,
} = require(tabActionsPath);
const { fillFormFieldsInFrame, triggerDeferredSearchEnterInFrame } = require(formFillerPath);
const {
  BRIDGE_VERSION,
  MAX_CLOSE_TABS,
  getOrCreateProfileIdentity,
  setProfileLabel,
  handleListTabs,
  handleCloseTabs,
  handleReadTabs,
  withTabExecutionLock,
} = require(bgPath);

// Bind imported functions for tests below
const evalFunc = extractTabMarkdownReadOnly;
const evalFillFunc = fillFormFieldsInFrame;
const evalCloseTabs = handleCloseTabs;
const evalClick = clickElementByRefInFrame;
const evalHover = hoverElementByRefInFrame;
const evalScroll = scrollTabViewportInFrame;

// Lightweight Mock DOM for Node.js
class MockNode {
  constructor(tag, attrs = {}, text = "") {
    this.tagName = tag.toUpperCase();
    this.nodeType = attrs.nodeType || 1;
    this.attrs = { ...attrs };
    this.className = attrs.class || "";
    this.id = attrs.id || "";
    this.host = attrs.host || null;
    this.children = [];
    this.parentElement = null;
    this.parentNode = null;
    this.shadowRoot = null;
    this._text = text;
    this._dispatchedEvents = [];
    this._dispatchedEventObjects = [];
    this.style = attrs.style && typeof attrs.style === "object" ? { ...attrs.style } : {};
    if (attrs.value !== undefined) this.value = String(attrs.value);
    for (const boolAttr of ["checked", "selected", "required", "multiple", "disabled", "readOnly"]) {
      if (attrs[boolAttr] !== undefined) {
        this[boolAttr] = Boolean(attrs[boolAttr]);
        if (!this[boolAttr]) {
          delete this.attrs[boolAttr];
        }
      }
    }
    if (attrs.scrollTop !== undefined) this.scrollTop = Number(attrs.scrollTop);
    if (attrs.scrollHeight !== undefined) this.scrollHeight = Number(attrs.scrollHeight);
    if (attrs.clientHeight !== undefined) this.clientHeight = Number(attrs.clientHeight);
    if (typeof attrs.checkVisibility === "function") {
      this.checkVisibility = attrs.checkVisibility;
    }
    if (attrs.rect && typeof attrs.rect === "object") {
      this.getBoundingClientRect = () => ({ ...attrs.rect });
    }
    if (attrs.href) this.href = attrs.href;
    if (text) this.appendChild(new MockTextNode(text));
  }

  getAttribute(name) { return this.attrs[name] ?? null; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  hasAttribute(name) { return name in this.attrs; }
  focus() {}
  dispatchEvent(evt) {
    if (evt && evt.type) {
      this._dispatchedEvents.push(evt.type);
      this._dispatchedEventObjects.push({
        type: evt.type,
        bubbles: Boolean(evt.bubbles),
        composed: Boolean(evt.composed),
      });
      if (evt.bubbles) {
        if (this.parentElement && typeof this.parentElement.dispatchEvent === "function") {
          this.parentElement.dispatchEvent(evt);
        } else if (this.parentNode && typeof this.parentNode.dispatchEvent === "function") {
          this.parentNode.dispatchEvent(evt);
        } else if (this.nodeType === 11 && this.host && evt.composed && typeof this.host.dispatchEvent === "function") {
          this.host.dispatchEvent(evt);
        }
      }
    }
    return true;
  }
  attachShadow(opts = { mode: "open" }) {
    if (opts && opts.mode === "closed") return null;
    const sr = new MockNode("#shadow-root", { host: this, nodeType: 11 });
    sr.getElementById = (id) => sr.querySelector(`#${id}`);
    this.shadowRoot = sr;
    return sr;
  }
  getRootNode(options = {}) {
    let curr = this;
    while (curr) {
      if (!options.composed && curr.nodeType === 11 && curr.host) return curr;
      if (curr.parentElement) {
        curr = curr.parentElement;
      } else if (curr.parentNode) {
        curr = curr.parentNode;
      } else if (options.composed && curr.host) {
        curr = curr.host;
      } else {
        return curr;
      }
    }
    return this;
  }
  click() {
    this._dispatchedEvents.push("click");
    const t = (this.getAttribute("type") || "").toLowerCase();
    if (this.tagName === "INPUT" && (t === "checkbox" || t === "radio")) {
      this.checked = t === "radio" ? true : !this.checked;
      this._dispatchedEvents.push("input", "change");
    } else if (["checkbox", "radio", "switch"].includes((this.getAttribute("role") || "").toLowerCase())) {
      const curr = this.getAttribute("aria-checked") === "true";
      this.setAttribute("aria-checked", curr ? "false" : "true");
      this._dispatchedEvents.push("change");
    }
  }
  get textContent() {
    if (this._text && this.children.length === 0) return this._text;
    return this.children.map(c => c.textContent || c.nodeValue || "").join("");
  }
  set textContent(val) {
    this._text = String(val ?? "");
    this.children = [];
    if (this._text) {
      this.appendChild(new MockTextNode(this._text));
    }
  }
  appendChild(child) {
    child.parentElement = this.nodeType === 1 ? this : null;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  get childNodes() { return this.children; }
  closest(selector) {
    let curr = this;
    while (curr) {
      if (curr.matches && curr.matches(selector)) return curr;
      curr = curr.parentElement;
    }
    return null;
  }
  matches(selector) {
    const parts = selector.split(",").map(p => p.trim());
    return parts.some(sel => {
      let s = sel;
      let notFilter = null;
      const notMatch = s.match(/:not\(([^)]+)\)/);
      if (notMatch) {
        notFilter = notMatch[1];
        s = s.replace(notMatch[0], "");
      }
      if (notFilter && this.matches(notFilter)) return false;

      let tagMatch = true, classMatch = true, attrMatch = true, idMatch = true;
      const idParts = s.match(/#[\w-]+/g);
      if (idParts) {
        idMatch = idParts.every(id => this.id === id.slice(1));
        s = s.replace(/#[\w-]+/g, "");
      }
      const tagPart = s.match(/^[a-zA-Z0-9-]+/);
      if (tagPart) {
        tagMatch = this.tagName.toLowerCase() === tagPart[0].toLowerCase();
        s = s.slice(tagPart[0].length);
      }
      const classParts = s.match(/\.[\w-]+/g);
      if (classParts) {
        const nodeClasses = this.className.split(/\s+/);
        classMatch = classParts.every(c => nodeClasses.includes(c.slice(1)));
        s = s.replace(/\.[\w-]+/g, "");
      }
      const attrParts = s.match(/\[([^\]]+)\]/g);
      if (attrParts) {
        attrMatch = attrParts.every(ap => {
          const inner = ap.slice(1, -1);
          if (inner.includes("=")) {
            const [k, v] = inner.split("=");
            const cleanV = v.replace(/['"]/g, "");
            if (k.endsWith("*")) {
              return (this.getAttribute(k.slice(0, -1)) || "").includes(cleanV);
            }
            return this.getAttribute(k) === cleanV;
          }
          return this.hasAttribute(inner);
        });
      }
      return tagMatch && classMatch && attrMatch && idMatch;
    });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    const results = [];
    const parts = selector.split(",").map(p => p.trim());
    const matchOne = (node, sel) => {
      if (!node || node.nodeType !== 1 || typeof node.matches !== "function") return false;
      const tokens = sel.split(/\s+/);
      if (tokens.length === 1) return node.matches(tokens[0]);
      if (node.matches(tokens[tokens.length - 1])) {
        let p = node.parentElement;
        for (let i = tokens.length - 2; i >= 0; i--) {
          while (p && !p.matches(tokens[i])) p = p.parentElement;
          if (!p) return false;
          p = p.parentElement;
        }
        return true;
      }
      return false;
    };
    const traverse = (node) => {
      if (!node || !node.children) return;
      for (const child of node.children) {
        for (const sel of parts) {
          if (matchOne(child, sel)) {
            if (!results.includes(child)) results.push(child);
            break;
          }
        }
        traverse(child);
      }
    };
    traverse(this);
    return results;
  }
  cloneNode(deep = true) {
    const clone = new MockNode(this.tagName, { ...this.attrs }, this._text);
    if (deep) {
      for (const c of this.children) clone.appendChild(c.cloneNode(deep));
    }
    return clone;
  }
  remove() {
    if (this.parentElement) {
      const idx = this.parentElement.children.indexOf(this);
      if (idx !== -1) this.parentElement.children.splice(idx, 1);
      this.parentElement = null;
    }
  }
}

function attachDocumentHelpers(docNode, title, bodyNode) {
  docNode.title = title;
  docNode.body = bodyNode;
  // Minimal `createElement` shim supporting `stripHtmlTags()` inside `extractTabMarkdownReadOnly`
  docNode.createElement = (_tag) => {
    let rawHtml = "";
    const decodeEntitiesAndStrip = (s) =>
      String(s || "")
        .replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">")
        .replace(/&amp;/g, "&")
        .replace(/&quot;/g, '"')
        .replace(/&#39;/g, "'")
        .replace(/&nbsp;/g, " ")
        .replace(/<[^>]+>/g, " ")
        .replace(/\s+/g, " ")
        .trim();
    return {
      set innerHTML(val) {
        rawHtml = String(val || "");
      },
      get textContent() {
        return decodeEntitiesAndStrip(rawHtml);
      },
      get innerText() {
        return decodeEntitiesAndStrip(rawHtml);
      },
    };
  };
  return docNode;
}

class MockTextNode {
  constructor(text) {
    this.nodeType = 3;
    this.nodeValue = text;
    this.textContent = text;
    this.parentElement = null;
    this.parentNode = null;
  }
  getRootNode(options = {}) {
    return this.parentNode && typeof this.parentNode.getRootNode === "function"
      ? this.parentNode.getRootNode(options)
      : this.parentElement && typeof this.parentElement.getRootNode === "function"
      ? this.parentElement.getRootNode(options)
      : this;
  }
}

global.Node = { ELEMENT_NODE: 1, TEXT_NODE: 3 };
global.window = {
  location: { href: "https://www.linkedin.com/jobs/view/999" },
  getComputedStyle: (el) => ({ display: "block", visibility: "visible", ...(el && el.style ? el.style : {}) }),
};

// ── Test 1: Page with LinkedIn Expanded Overlay & Messages ──
const root = new MockNode("html");
const body = root.appendChild(new MockNode("body"));
const main = body.appendChild(new MockNode("main"));
main.appendChild(new MockNode("h1", {}, "Senior AI Engineer - Nexus Core Team"));
main.appendChild(new MockNode("p", {}, "We are seeking a Senior AI Engineer to architect, build, and maintain production autonomous multi-agent swarms, local tool execution bridges, and real-time Chrome browser integrations. The ideal candidate has deep expertise in Python, asyncio, LangGraph, TypeScript, and modern distributed systems. You will collaborate closely with product and systems engineering to deliver high-reliability agentic workflows."));

const aside = body.appendChild(new MockNode("aside", { class: "msg-overlay-container" }));

// Minimized bubble (should be skipped)
const minBubble = aside.appendChild(new MockNode("div", { class: "msg-overlay-conversation-bubble msg-overlay-conversation-bubble--is-minimized" }));
minBubble.appendChild(new MockNode("header", { class: "msg-overlay-bubble-header" }))
  .appendChild(new MockNode("h2", { class: "msg-overlay-bubble-header__title" }, "Hidden Minimized"));

// Expanded bubble
const expBubble = aside.appendChild(new MockNode("div", { class: "msg-overlay-conversation-bubble msg-overlay-conversation-bubble--is-expanded" }));
const expHeader = expBubble.appendChild(new MockNode("header", { class: "msg-overlay-bubble-header" }));
const titleH2 = expHeader.appendChild(new MockNode("h2", { class: "msg-overlay-bubble-header__title" }));
titleH2.appendChild(new MockNode("a", { href: "https://www.linkedin.com/in/janedoe/" }, "Jane Doe, 1st"));
expHeader.appendChild(new MockNode("span", { class: "msg-overlay-bubble-header__status" }, "Active now"));

const listUl = expBubble.appendChild(new MockNode("div", { class: "msg-s-message-list-container" }))
  .appendChild(new MockNode("ul", { class: "msg-s-message-list" }));

const grp1 = listUl.appendChild(new MockNode("li", { class: "msg-s-message-group" }));
const meta1 = grp1.appendChild(new MockNode("div", { class: "msg-s-message-group__meta" }));
meta1.appendChild(new MockNode("span", { class: "msg-s-message-group__name" }, "Jane Doe"));
meta1.appendChild(new MockNode("time", { class: "msg-s-message-group__timestamp" }, "10:14 AM"));

const evt1 = grp1.appendChild(new MockNode("div", { class: "msg-s-event-listitem" }));
const b1 = evt1.appendChild(new MockNode("div", { class: "msg-s-event-listitem__body" }));
b1.appendChild(new MockTextNode("Hi William, saw your profile! Check role: "));
b1.appendChild(new MockNode("a", { href: "https://jobs.example.com/ai-eng" }, "AI Engineer"));

const grp2 = listUl.appendChild(new MockNode("li", { class: "msg-s-message-group msg-s-message-group--viewer" }));
const meta2 = grp2.appendChild(new MockNode("div", { class: "msg-s-message-group__meta" }));
meta2.appendChild(new MockNode("span", { class: "msg-s-message-group__name" }, "William"));
meta2.appendChild(new MockNode("time", { class: "msg-s-message-group__timestamp" }, "10:20 AM"));

const evt2 = grp2.appendChild(new MockNode("div", { class: "msg-s-event-listitem" }));
const b2 = evt2.appendChild(new MockNode("div", { class: "msg-s-event-listitem__body" }));
b2.appendChild(new MockTextNode("Thanks Jane, reviewing the job spec now!"));

// Cookie dialog (must be ignored)
body.appendChild(new MockNode("div", { role: "dialog", class: "cookie-consent-banner" }))
  .appendChild(new MockNode("p", {}, "Accept cookies"));

global.document = attachDocumentHelpers(root, "Senior AI Engineer Job", body);

// Execute extractTabMarkdownReadOnly
const result1 = evalFunc(20000);

// Assertions on result 1
if (!result1.markdown.includes("## Active Chat & Floating Overlays")) throw new Error("Missing Active Chat header");
if (!result1.markdown.includes("### Jane Doe")) throw new Error("Missing Jane Doe participant header");
if (!result1.markdown.includes("- **Sender:** Jane Doe (10:14 AM)")) throw new Error("Missing Jane Doe sender line");
if (!result1.markdown.includes("> Hi William, saw your profile! Check role: [AI Engineer](https://jobs.example.com/ai-eng)")) throw new Error("Missing Jane Doe message body or link");
if (!result1.markdown.includes("- **Sender:** William (10:20 AM)")) throw new Error("Missing William sender line");
if (!result1.markdown.includes("> Thanks Jane, reviewing the job spec now!")) throw new Error("Missing William message body");

if (result1.markdown.includes("Active now")) throw new Error("Status indicator 'Active now' was not stripped");
if (result1.markdown.includes("Hidden Minimized")) throw new Error("Minimized bubble was not skipped");
if (result1.markdown.includes("Accept cookies")) throw new Error("Cookie consent banner was not skipped");

// ── Test 2: Clean Page with No Overlays ──
const root2 = new MockNode("html");
const body2 = root2.appendChild(new MockNode("body"));
const main2 = body2.appendChild(new MockNode("main"));
main2.appendChild(new MockNode("h1", {}, "Clean Documentation Page"));
main2.appendChild(new MockNode("p", {}, "This is standard documentation content for the Nexus browser bridge. It provides a comprehensive explanation of how read-only DOM extraction works, ensuring that pages with no floating overlays or active dialogs return clean rendered Markdown without any injected overlay sections. The progressive enhancement model guarantees zero side effects for ordinary web pages."));

global.document = attachDocumentHelpers(root2, "Documentation", body2);

const result2 = evalFunc(20000);
if (result2.markdown.includes("## Active Chat & Floating Overlays")) {
  throw new Error("Clean page should not contain Active Chat header");
}
if (!result2.markdown.includes("Clean Documentation Page")) {
  throw new Error("Missing main content on clean page");
}

// ── Test 3: Rich DOM with duplicate metaDescription + duplicate JobPosting JSON-LD (no payload tripling) ──
const sharedJdParagraph =
  "Merge is the connectivity layer for AI agents. Build scalable enterprise API integrations, lead technical discovery sessions, architect proof-of-concept connectors in Python and TypeScript, and collaborate with product engineering across customer deployments.";
const bottomMarker = "EQUAL_OPPORTUNITY_BOTTOM_ANCHOR_TEXT_PRESERVED";
const root3 = new MockNode("html");
const head3 = root3.appendChild(new MockNode("head"));
head3.appendChild(new MockNode("meta", { name: "description", content: sharedJdParagraph }));
head3.appendChild(
  new MockNode(
    "script",
    { type: "application/ld+json" },
    JSON.stringify({
      "@type": "JobPosting",
      title: "Solutions Engineer",
      hiringOrganization: { name: "Merge" },
      description: `<p>${sharedJdParagraph}</p>`,
    })
  )
);
const body3 = root3.appendChild(new MockNode("body"));
const main3 = body3.appendChild(new MockNode("main"));
main3.appendChild(new MockNode("h1", {}, "Solutions Engineer"));
main3.appendChild(new MockNode("p", {}, sharedJdParagraph));
main3.appendChild(new MockNode("p", {}, `Compensation and benefits details. ${bottomMarker}`));

global.document = attachDocumentHelpers(root3, "Solutions Engineer @ Merge", body3);
const result3 = evalFunc(1500);
if (result3.markdown.includes("**Meta Description:**")) {
  throw new Error("Rich DOM should NOT duplicate Meta Description");
}
if (result3.markdown.includes("### Structured Schema")) {
  throw new Error("Rich DOM should NOT duplicate Structured Schema JobPosting when text is already in cleanMarkdown");
}
if (!result3.markdown.includes(bottomMarker)) {
  throw new Error("Bottom of cleanMarkdown was unexpectedly dropped/truncated");
}

// ── Test 4: /application form subpage (long form DOM lacking JD) + JobPosting JSON-LD + duplicate metaDescription ──
const root4 = new MockNode("html");
const head4 = root4.appendChild(new MockNode("head"));
head4.appendChild(new MockNode("meta", { name: "description", content: sharedJdParagraph }));
head4.appendChild(
  new MockNode(
    "script",
    { type: "application/ld+json" },
    JSON.stringify({
      "@type": "JobPosting",
      title: "Solutions Engineer",
      hiringOrganization: { name: "Merge" },
      description: `<p>${sharedJdParagraph}</p>`,
    })
  )
);
const body4 = root4.appendChild(new MockNode("body"));
const main4 = body4.appendChild(new MockNode("main"));
main4.appendChild(new MockNode("h1", {}, "Apply for Solutions Engineer"));
main4.appendChild(
  new MockNode(
    "p",
    {},
    "Application Form: First Name, Last Name, Email Address, Phone Number, LinkedIn Profile URL, Resume Upload, Work Authorization Sponsorship Question, Voluntary Equal Employment Opportunity Self-Identification Disclosure, Veteran Status, Disability Self-Identification Form. Please verify all fields before submitting your application."
  )
);

global.document = attachDocumentHelpers(root4, "Apply — Solutions Engineer", body4);
const result4 = evalFunc(20000);
if (!result4.markdown.includes("### Structured Schema (JobPosting)")) {
  throw new Error("/application form subpage missing JD text MUST include JobPosting JSON-LD");
}
if (!result4.markdown.includes("Merge is the connectivity layer for AI agents.")) {
  throw new Error("Included JobPosting JSON-LD must preserve the schema description");
}
if (result4.markdown.includes("**Meta Description:**")) {
  throw new Error("Duplicate Meta Description must be suppressed once JSON-LD fallback already covers it");
}

// ── Test 5: Sparse SPA shell DOM + substantial metaDescription (no JSON-LD) ──
const root5 = new MockNode("html");
const head5 = root5.appendChild(new MockNode("head"));
head5.appendChild(new MockNode("meta", { name: "description", content: sharedJdParagraph }));
const body5 = root5.appendChild(new MockNode("body"));
body5.appendChild(new MockNode("p", {}, "Loading application..."));

global.document = attachDocumentHelpers(root5, "Loading...", body5);
const result5 = evalFunc(20000);
if (!result5.markdown.includes("**Meta Description:**")) {
  throw new Error("Sparse SPA shell DOM without JSON-LD MUST include substantial Meta Description");
}

// ── Test 6: Luma-style non-ARIA fixed portal registration modal + form controls ──
const root6 = new MockNode("html");
const body6 = root6.appendChild(new MockNode("body"));
const next6 = body6.appendChild(new MockNode("div", { id: "__next" }));
const main6 = next6.appendChild(new MockNode("main"));
main6.appendChild(new MockNode("h1", {}, "Health Frontier NYC Hackathon"));
main6.appendChild(
  new MockNode(
    "p",
    {},
    "AI x Health x Bio Hackathon in New York City. Join 100 engineers, founders, researchers, and builders for a 1.5-day hands-on sprint exploring clinical AI, personal health agents, biology, and reliable AI infrastructure with experienced mentors, curated healthcare datasets, technical demos, and technology partners across New York City."
  )
);

const portal6 = body6.appendChild(
  new MockNode("div", {
    class: "lux-modal-backdrop",
    style: { position: "fixed" },
    rect: { width: 520, height: 680 },
  })
);
portal6.appendChild(new MockNode("h2", {}, "Your Info"));
portal6.appendChild(new MockNode("p", {}, "William Volodarsky (bill@williamvolodarsky.com)"));
const form6 = portal6.appendChild(new MockNode("form"));

const lblCompany = form6.appendChild(new MockNode("label", {}, "What company do you work for? *"));
lblCompany.appendChild(new MockNode("input", { type: "text", required: true, value: "" }));

const lblTitle = form6.appendChild(new MockNode("label", {}, "What is your job title? *"));
lblTitle.appendChild(new MockNode("input", { type: "text", required: true, value: "" }));

const lblLinkedin = form6.appendChild(new MockNode("label", {}, "What's your LinkedIn profile? *"));
lblLinkedin.appendChild(
  new MockNode("input", { type: "url", required: true, value: "https://linkedin.com/in/william" })
);

const lblGithub = form6.appendChild(
  new MockNode("label", {}, "What's your Github, Gitlab, Bitbucket or other profile? (N/A if none)")
);
lblGithub.appendChild(new MockNode("input", { type: "text", placeholder: "github.com/username" }));

const lblWhy = form6.appendChild(new MockNode("label", {}, "Why do you want to join?"));
lblWhy.appendChild(
  new MockNode(
    "textarea",
    { required: true, placeholder: "Tell us about your project" },
    "Building local multi-agent systems"
  )
);

const lblLevel = form6.appendChild(new MockNode("label", {}, "Experience Level"));
const selLevel = lblLevel.appendChild(new MockNode("select", { required: true }));
selLevel.appendChild(new MockNode("option", { value: "junior" }, "Junior"));
selLevel.appendChild(new MockNode("option", { value: "senior", selected: true }, "Senior"));
selLevel.appendChild(new MockNode("option", { value: "staff" }, "Staff"));

const lblTerms = form6.appendChild(new MockNode("label"));
lblTerms.appendChild(new MockNode("input", { type: "checkbox", checked: true }));
lblTerms.appendChild(new MockTextNode("Agree to hackathon rules"));

const lblSkills = form6.appendChild(new MockNode("label", {}, "What's your primary skill set? *"));
lblSkills.appendChild(
  new MockNode(
    "div",
    { role: "combobox", "aria-required": "true", "aria-controls": "skills-lb" },
    "Select one or more"
  )
);
const listbox6 = portal6.appendChild(new MockNode("div", { id: "skills-lb", role: "listbox" }));
listbox6.appendChild(new MockNode("div", { role: "option" }, "AI/ML Engineering"));
listbox6.appendChild(new MockNode("div", { role: "option" }, "Full-Stack"));

const lblPlan = form6.appendChild(new MockNode("label", {}, "How do you plan to participate? *"));
lblPlan.appendChild(
  new MockNode("button", { role: "combobox", "aria-haspopup": "listbox", "aria-required": "true" }, "Select an option")
);

global.document = attachDocumentHelpers(root6, "Health Frontier NYC Hackathon · Luma", body6);
const result6 = evalFunc(20000);
if (!result6.markdown.includes("## Active Modal / Dialog")) throw new Error("Test 6 missing Active Modal / Dialog header");
if (!result6.markdown.includes("### Your Info")) throw new Error("Test 6 missing Your Info modal header");
if (!result6.markdown.includes("What company do you work for? *")) throw new Error("Test 6 missing company label");
if (!result6.markdown.includes("What is your job title? *")) throw new Error("Test 6 missing job title label");
if (!result6.markdown.includes("What's your LinkedIn profile? *")) throw new Error("Test 6 missing LinkedIn label");
if (!result6.markdown.includes("https://linkedin.com/in/william")) throw new Error("Test 6 missing typed URL value");
if (!result6.markdown.includes('placeholder="github.com/username"')) throw new Error("Test 6 missing placeholder");
if (!result6.markdown.includes("Building local multi-agent systems")) throw new Error("Test 6 missing textarea value");
if (!result6.markdown.includes('selected="Senior"') || !result6.markdown.includes("Junior | Senior | Staff")) {
  throw new Error("Test 6 missing select value or options");
}
if (!result6.markdown.includes("[x] Agree to hackathon rules")) throw new Error("Test 6 missing checked checkbox");
if (!result6.markdown.includes("Select one or more") || !result6.markdown.includes("AI/ML Engineering | Full-Stack")) {
  throw new Error("Test 6 missing combobox label or controlled options");
}
if (!result6.markdown.includes("Select an option")) throw new Error("Test 6 missing second combobox");
if (!result6.markdown.includes("Join 100 engineers, founders, researchers")) {
  throw new Error("Test 6 missing background event description");
}
if (result6.markdown.includes("- **Sender:**")) {
  throw new Error("Test 6 must NOT mislabel registration modal as chat Sender");
}

// ── Test 7: Form dialog containing `data-testid="error-message"` (must not trigger chat mode) ──
const root7 = new MockNode("html");
const body7 = root7.appendChild(new MockNode("body"));
const main7 = body7.appendChild(new MockNode("main"));
main7.appendChild(new MockNode("p", {}, "Background application overview content that exceeds minimum length thresholds for semantic primary extraction in Nexus Browser Bridge DOM parsing tests."));
const dlg7 = body7.appendChild(new MockNode("div", { role: "dialog", "aria-modal": "true" }));
dlg7.appendChild(new MockNode("h2", {}, "Complete Application"));
dlg7.appendChild(new MockNode("p", { "data-testid": "error-message" }, "Please fix highlighted fields."));
const f7 = dlg7.appendChild(new MockNode("form"));
f7.appendChild(new MockNode("label", {}, "Full Name *")).appendChild(new MockNode("input", { type: "text", required: true }));
f7.appendChild(new MockNode("label", {}, "Email *")).appendChild(new MockNode("input", { type: "email", required: true }));

global.document = attachDocumentHelpers(root7, "Complete Application", body7);
const result7 = evalFunc(20000);
if (!result7.markdown.includes("## Active Modal / Dialog")) throw new Error("Test 7 missing Active Modal / Dialog");
if (result7.markdown.includes("## Active Chat & Floating Overlays") || result7.markdown.includes("- **Sender:**")) {
  throw new Error("Test 7 form dialog with error-message testid was hijacked by chat parser");
}
if (!result7.markdown.includes("Full Name *") || !result7.markdown.includes("Email *")) {
  throw new Error("Test 7 dropped form inputs");
}

// ── Test 8: Truncation budget protection preserves active `aria-modal="true"` form dialog ──
const root8 = new MockNode("html");
const body8 = root8.appendChild(new MockNode("body"));
const main8 = body8.appendChild(new MockNode("main"));
const longFiller = "Detailed background hackathon logistics and partner descriptions. ".repeat(80);
main8.appendChild(new MockNode("p", {}, longFiller));
const dlg8 = body8.appendChild(new MockNode("div", { "aria-modal": "true" }));
dlg8.appendChild(new MockNode("h2", {}, "Registration Questions"));
const f8 = dlg8.appendChild(new MockNode("form"));
f8.appendChild(new MockNode("label", {}, "Target Role *")).appendChild(new MockNode("input", { type: "text", required: true }));

global.document = attachDocumentHelpers(root8, "Long Event Page", body8);
const result8 = evalFunc(1200);
if (!result8.truncated) throw new Error("Test 8 expected truncated === true");
if (!result8.markdown.includes("## Active Modal / Dialog") || !result8.markdown.includes("Target Role *")) {
  throw new Error("Test 8 truncated away active modal form fields");
}

// ── Test 9: Closed opacity:0 modal skipped & password field redacted ──
const root9 = new MockNode("html");
const body9 = root9.appendChild(new MockNode("body"));
const main9 = body9.appendChild(new MockNode("main"));
main9.appendChild(new MockNode("h1", {}, "Account Security"));
const loginForm9 = main9.appendChild(new MockNode("form"));
loginForm9.appendChild(new MockNode("label", {}, "Password")).appendChild(
  new MockNode("input", { type: "password", value: "SuperSecret99!" })
);
main9.appendChild(
  new MockNode(
    "p",
    {},
    "Additional security policy details ensuring the main container passes semantic extraction thresholds cleanly across DOM runs. Two-factor authentication, hardware security keys, session timeouts, and strict password hygiene protect your workspace account against unauthorized access across all connected sessions."
  )
);
const hiddenModal9 = body9.appendChild(
  new MockNode("div", { class: "lux-modal", style: { position: "fixed", opacity: "0" } })
);
hiddenModal9.appendChild(new MockNode("h2", {}, "CLOSED_OPACITY_ZERO_MODAL"));
hiddenModal9.appendChild(new MockNode("p", {}, "This closed modal content must never appear in extracted markdown."));

global.document = attachDocumentHelpers(root9, "Account Security", body9);
const result9 = evalFunc(20000);
if (result9.markdown.includes("CLOSED_OPACITY_ZERO_MODAL")) {
  throw new Error("Test 9 failed to skip opacity:0 closed modal");
}
if (result9.markdown.includes("SuperSecret99!") || !result9.markdown.includes("(redacted)")) {
  throw new Error("Test 9 failed to redact password input value");
}

// ── Test 10: includeRefs=true stamps data-nexus-ref on form controls (skipping password), reuses modal refs ──
const root10 = new MockNode("html");
const body10 = root10.appendChild(new MockNode("body"));
const main10 = body10.appendChild(new MockNode("main"));
main10.appendChild(new MockNode("h1", {}, "Therapist Intake Form"));
main10.appendChild(
  new MockNode(
    "p",
    {},
    "Complete your initial consultation request below so our care coordinator can match you with an in-network clinician and verify your scheduling preferences for an initial 45-minute telehealth or in-person intake."
  )
);
const form10 = main10.appendChild(new MockNode("form"));
const inpName10 = form10.appendChild(new MockNode("label", {}, "Full Name *")).appendChild(
  new MockNode("input", { type: "text", required: true, name: "full_name" })
);
const inpEmail10 = form10.appendChild(new MockNode("label", {}, "Email *")).appendChild(
  new MockNode("input", { type: "email", required: true, name: "email" })
);
const inpPass10 = form10.appendChild(new MockNode("label", {}, "Portal Password")).appendChild(
  new MockNode("input", { type: "password", value: "pw123" })
);
const txtNotes10 = form10.appendChild(new MockNode("label", {}, "Goals")).appendChild(
  new MockNode("textarea", { placeholder: "What brings you in?" })
);
const selIns10 = form10.appendChild(new MockNode("label", {}, "Insurance")).appendChild(new MockNode("select"));
selIns10.appendChild(new MockNode("option", { value: "aetna" }, "Aetna"));
selIns10.appendChild(new MockNode("option", { value: "bcbs" }, "Blue Cross"));
const chkTele10 = form10.appendChild(new MockNode("label"));
const chkInput10 = chkTele10.appendChild(new MockNode("input", { type: "checkbox", checked: false }));
chkTele10.appendChild(new MockTextNode("Prefer Telehealth"));
const edBox10 = form10.appendChild(new MockNode("div", { contenteditable: "true", "aria-placeholder": "Extra notes" }));

// Also add an interactive credit-card field & submit button inside a fixed portal modal to test blocking & ref reuse
const portal10 = body10.appendChild(
  new MockNode("div", { class: "lux-modal", style: { position: "fixed" }, rect: { width: 420, height: 320 } })
);
portal10.appendChild(new MockNode("h2", {}, "Additional Details"));
const inpCard10 = portal10.appendChild(new MockNode("label", {}, "Credit Card Number")).appendChild(
  new MockNode("input", { type: "text", autocomplete: "cc-number", name: "cc_number" })
);
const inpSub10 = portal10.appendChild(new MockNode("input", { type: "submit", value: "Book Appointment" }));
portal10.appendChild(new MockNode("input", { type: "file", name: "insurance_card" }));

global.document = attachDocumentHelpers(root10, "Therapist Intake", body10);
const result10 = evalFunc(20000, true);
const nameRef = inpName10.getAttribute("data-nexus-ref");
const emailRef = inpEmail10.getAttribute("data-nexus-ref");
const txtRef = txtNotes10.getAttribute("data-nexus-ref");
const selRef = selIns10.getAttribute("data-nexus-ref");
const chkRef = chkInput10.getAttribute("data-nexus-ref");
const edRef = edBox10.getAttribute("data-nexus-ref");
const cardRef = inpCard10.getAttribute("data-nexus-ref");

if (!nameRef || !nameRef.startsWith("f0_")) throw new Error("Test 10 failed to stamp f0_ ref on text input");
if (!result10.markdown.includes(`ref=${nameRef}`) || !result10.markdown.includes(`ref=${selRef}`)) {
  throw new Error("Test 10 missing ref= handles in rendered Markdown");
}
if (!result10.markdown.includes(`[ref=${chkRef}]`)) {
  throw new Error("Test 10 missing [ref=...] on checkbox");
}
if (!result10.markdown.includes(`ref=${edRef}`)) {
  throw new Error("Test 10 missing ref= on contenteditable");
}
if (inpPass10.getAttribute("data-nexus-ref") !== null) {
  throw new Error("Test 10 must NOT stamp data-nexus-ref on password inputs");
}
if (inpSub10.getAttribute("data-nexus-ref") !== null) {
  throw new Error("Test 10 must NOT stamp data-nexus-ref on submit buttons");
}

// ── Test 11: fillFormFieldsInFrame fills text, textarea, select, checkbox, and contenteditable + highlights ──
const fillRes11 = evalFillFunc({
  [nameRef]: "William Volodarsky",
  [emailRef]: "bill@example.com",
  [txtRef]: "Seeking CBT / ADHD support; flexible afternoons.",
  [selRef]: "Blue Cross",
  [chkRef]: true,
  [edRef]: "Tuesday or Thursday after 2pm works best.",
});
if (fillRes11[nameRef].status !== "filled" || inpName10.value !== "William Volodarsky") {
  throw new Error("Test 11 failed to fill text input");
}
if (!inpName10._dispatchedEvents.includes("input") || !inpName10._dispatchedEvents.includes("change")) {
  throw new Error("Test 11 failed to dispatch input/change events on text input");
}
if (inpName10.getAttribute("data-nexus-filled") !== "true" || !inpName10.style.outline.includes("#0284c7")) {
  throw new Error("Test 11 failed to set visual review highlight on filled input");
}
if (fillRes11[txtRef].status !== "filled" || txtNotes10.value !== "Seeking CBT / ADHD support; flexible afternoons.") {
  throw new Error("Test 11 failed to fill textarea");
}
if (fillRes11[selRef].status !== "filled" || selIns10.value !== "bcbs") {
  throw new Error("Test 11 failed to match select option by label");
}
if (fillRes11[chkRef].status !== "filled" || chkInput10.checked !== true) {
  throw new Error("Test 11 failed to toggle checkbox");
}
if (fillRes11[edRef].status !== "filled" || edBox10.textContent !== "Tuesday or Thursday after 2pm works best.") {
  throw new Error("Test 11 failed to fill contenteditable");
}

// ── Test 12: fillFormFieldsInFrame hard-blocks password, submit, file, disabled, readOnly, and payment/SSN ──
const blockRoot = new MockNode("html");
const blockBody = blockRoot.appendChild(new MockNode("body"));
const bForm = blockBody.appendChild(new MockNode("form"));
const bPass = bForm.appendChild(new MockNode("input", { type: "password", "data-nexus-ref": "b_pass", value: "orig" }));
const bSub = bForm.appendChild(new MockNode("button", { type: "submit", "data-nexus-ref": "b_sub" }, "Submit"));
const bFile = bForm.appendChild(new MockNode("input", { type: "file", "data-nexus-ref": "b_file" }));
const bDis = bForm.appendChild(new MockNode("input", { type: "text", disabled: true, "data-nexus-ref": "b_dis", value: "locked" }));
const bRo = bForm.appendChild(new MockNode("input", { type: "text", readOnly: true, "data-nexus-ref": "b_ro", value: "ro" }));
const bSsn = bForm.appendChild(new MockNode("input", { type: "text", name: "ssn", "data-nexus-ref": "b_ssn", value: "" }));
const bCc = bForm.appendChild(new MockNode("input", { type: "text", autocomplete: "cc-csc", "data-nexus-ref": "b_cc", value: "" }));

global.document = attachDocumentHelpers(blockRoot, "Blocked Controls", blockBody);
const fillRes12 = evalFillFunc({
  b_pass: "hacked",
  b_sub: "click",
  b_file: "/etc/passwd",
  b_dis: "override",
  b_ro: "override",
  b_ssn: "123-45-6789",
  b_cc: "999",
});
for (const k of ["b_pass", "b_sub", "b_file", "b_dis", "b_ro", "b_ssn", "b_cc"]) {
  if (!fillRes12[k] || fillRes12[k].status !== "blocked") {
    throw new Error(`Test 12 failed to block '${k}'`);
  }
}
if (bPass.value !== "orig" || bDis.value !== "locked" || bRo.value !== "ro" || bSsn.value !== "" || bCc.value !== "") {
  throw new Error("Test 12 mutated a blocked field");
}
if (cardRef) {
  global.document = attachDocumentHelpers(root10, "Therapist Intake", body10);
  const cardRes = evalFillFunc({ [cardRef]: "4111" });
  if (cardRes[cardRef].status !== "blocked") {
    throw new Error("Test 12 failed to block cc-number field stamped during Test 10");
  }
}

// ── Test 13: Unmatched <select> option returns skipped with option hints; unknown ref omitted from frame map ──
global.document = attachDocumentHelpers(root10, "Therapist Intake", body10);
const fillRes13 = evalFillFunc({
  [selRef]: "Nonexistent Plan",
  f0_999: "should not exist",
});
if (fillRes13[selRef].status !== "skipped" || !fillRes13[selRef].reason.includes("Aetna")) {
  throw new Error("Test 13 expected skipped select with available options hint");
}
if ("f0_999" in fillRes13) {
  throw new Error("Test 13 expected unknown ref to be absent from frame outcome map");
}

// ── Test 14: handleCloseTabs closes normal tabs, protects pinned by default, deduplicates, and handles missing IDs ──
async function runCloseTabsTests() {
  const mockTabs = new Map([
    [101, { id: 101, title: "Docs Tab", url: "https://example.com/docs", pinned: false }],
    [102, { id: 102, title: "Pinned Inbox", url: "https://mail.example.com", pinned: true }],
    [103, { id: 103, title: "Temp Search", url: "https://example.com/search", pinned: false }],
  ]);
  const removedIds = [];

  global.chrome = {
    tabs: {
      get: async (tabId) => {
        if (!mockTabs.has(tabId)) {
          throw new Error(`No tab with id: ${tabId}.`);
        }
        return mockTabs.get(tabId);
      },
      remove: async (tabId) => {
        if (!mockTabs.has(tabId)) {
          throw new Error(`No tab with id: ${tabId}.`);
        }
        mockTabs.delete(tabId);
        removedIds.push(tabId);
      },
    },
  };

  // Deduplicates repeated tab IDs, skips pinned tab 102, records missing 999 as not_found, closes 101
  const res14 = await evalCloseTabs({ tab_ids: [101, 102, 101, 999], allow_pinned: false });
  if (res14.requested_count !== 3 || res14.closed_count !== 1 || res14.skipped_count !== 1 || res14.not_found_count !== 1) {
    throw new Error(`Test 14 unexpected summary counts: ${JSON.stringify(res14)}`);
  }
  if (removedIds.length !== 1 || removedIds[0] !== 101) {
    throw new Error(`Test 14 expected only tab 101 removed, got: ${JSON.stringify(removedIds)}`);
  }
  if (res14.tabs[1].status !== "skipped" || !res14.tabs[1].pinned) {
    throw new Error("Test 14 expected pinned tab 102 to be skipped");
  }
  if (res14.tabs[2].status !== "not_found") {
    throw new Error("Test 14 expected missing tab 999 to report not_found");
  }

  // Test 15: allow_pinned: true closes pinned tab 102 and normal tab 103
  const res15 = await evalCloseTabs({ tab_ids: [102, 103], allow_pinned: true });
  if (res15.closed_count !== 2 || res15.skipped_count !== 0 || mockTabs.size !== 0) {
    throw new Error(`Test 15 expected both tabs closed: ${JSON.stringify(res15)}`);
  }

  // Test 16: Reject empty, non-positive, boolean, and >20 tab_ids payloads
  const badPayloads = [
    { tab_ids: [] },
    { tab_ids: [0] },
    { tab_ids: [-5] },
    { tab_ids: [true] },
    { tab_ids: Array.from({ length: 21 }, (_, idx) => idx + 1) },
  ];
  for (const bad of badPayloads) {
    let threw = false;
    try {
      await evalCloseTabs(bad);
    } catch (_err) {
      threw = true;
    }
    if (!threw) {
      throw new Error(`Test 16 expected error for invalid payload: ${JSON.stringify(bad)}`);
    }
  }
}

runCloseTabsTests()
  .then(async () => {
    // ── Test 17: Google Messages SPA Inbox + Active Thread + Attachments + Non-Submit Button Refs ──
    const origHref = global.window.location.href;
    global.window.location.href = "https://messages.google.com/web/conversations/CghGd93jDh0tWhIBMg";

    const msgRoot = new MockNode("html");
    const msgBody = msgRoot.appendChild(new MockNode("body"));

    const navList = msgBody.appendChild(new MockNode("nav"));
    const convList = navList.appendChild(new MockNode("mws-conversations-list"));
    const conv1 = convList.appendChild(
      new MockNode("mws-conversation-list-item", { "data-e2e-is-unread": "true" })
    );
    const conv1Anchor = conv1.appendChild(new MockNode("a", { href: "/web/conversations/CghGd93jDh0tWhIBMg" }));
    conv1Anchor.appendChild(new MockNode("h2", { "data-e2e-conversation-name": "" }, "Kathleen McMahon"));
    conv1Anchor.appendChild(new MockNode("mws-relative-timestamp", {}, "10:00 PM"));
    conv1Anchor.appendChild(new MockNode("mws-conversation-snippet", {}, "Still no HBO"));

    const conv2 = convList.appendChild(new MockNode("mws-conversation-list-item"));
    const conv2Anchor = conv2.appendChild(new MockNode("a", { href: "/web/conversations/thread-2" }));
    conv2Anchor.appendChild(new MockNode("h2", { "data-e2e-conversation-name": "" }, "Kanishk"));
    conv2Anchor.appendChild(new MockNode("mws-relative-timestamp", {}, "Yesterday"));
    conv2Anchor.appendChild(new MockNode("mws-conversation-snippet", {}, "Sounds good"));

    const msgMain = msgBody.appendChild(
      new MockNode("main", { scrollTop: 400, scrollHeight: 1200, clientHeight: 600, rect: { left: 0, width: 800 } })
    );
    msgMain.appendChild(new MockNode("h2", { "data-e2e-header-title": "" }, "Kathleen McMahon"));
    const loadMoreBtn = msgMain.appendChild(new MockNode("button", { type: "button" }, "Load more messages"));

    const threadWrap = msgMain.appendChild(
      new MockNode("div", { scrollTop: 300, scrollHeight: 900, clientHeight: 450 })
    );
    threadWrap.appendChild(new MockNode("mws-tombstone", {}, "Today · 7:50 PM"));

    const w1 = threadWrap.appendChild(
      new MockNode("mws-message-wrapper", {
        "aria-label": "Kathleen McMahon said: HBO still not working",
        "is-outgoing": "false",
      })
    );
    w1.appendChild(new MockNode("mws-text-message-part", {}, "HBO still not working"));
    w1.appendChild(new MockNode("mws-absolute-timestamp", {}, "7:50 PM"));
    const msgImg = w1.appendChild(
      new MockNode("img", { src: "blob:https://messages.google.com/img-1", alt: "TV screen photo" })
    );

    const w2 = threadWrap.appendChild(
      new MockNode("mws-message-wrapper", {
        "aria-label": "You said: Try switching HDMI 2",
        "is-outgoing": "true",
      })
    );
    w2.appendChild(new MockNode("mws-text-message-part", {}, "Try switching HDMI 2"));
    w2.appendChild(new MockNode("mws-absolute-timestamp", {}, "7:52 PM"));

    const composeBox = msgMain.appendChild(
      new MockNode("div", { contenteditable: "true", "aria-placeholder": "Text message" })
    );
    const sendBtn = msgMain.appendChild(
      new MockNode("button", { type: "button", "data-e2e-send-text-button": "", "aria-label": "Send SMS" }, "Send")
    );

    global.document = attachDocumentHelpers(msgRoot, "Google Messages for web: Conversations", msgBody);
    const res17 = evalFunc(20000, true);
    if (!res17.markdown.includes("## Inbox Conversations (2 visible)")) {
      throw new Error("Test 17 missing Inbox Conversations sidebar block");
    }
    if (!res17.markdown.includes("**[UNREAD]** [Kathleen McMahon](https://messages.google.com/web/conversations/CghGd93jDh0tWhIBMg)")) {
      throw new Error(`Test 17 missing unread link with resolved URL: ${res17.markdown}`);
    }
    if (!res17.markdown.includes("**[Kathleen McMahon · 7:50 PM]:** HBO still not working")) {
      throw new Error(`Test 17 missing incoming speaker attribution: ${res17.markdown}`);
    }
    if (!res17.markdown.includes("📷 [Image Attachment #1: TV screen photo]")) {
      throw new Error("Test 17 missing image attachment marker");
    }
    if (!msgImg.getAttribute("data-nexus-media-id")) {
      throw new Error("Test 17 failed to stamp data-nexus-media-id on message image");
    }
    if (!res17.markdown.includes("**[You · 7:52 PM]:** Try switching HDMI 2")) {
      throw new Error("Test 17 missing outgoing 'You' attribution");
    }
    const loadRef = loadMoreBtn.getAttribute("data-nexus-ref");
    const compRef = composeBox.getAttribute("data-nexus-ref");
    if (!loadRef || !res17.markdown.includes(`ref=${loadRef}`)) {
      throw new Error("Test 17 failed to stamp ref on 'Load more messages' button");
    }
    if (!compRef || !res17.markdown.includes(`ref=${compRef}`)) {
      throw new Error("Test 17 failed to stamp ref on compose box");
    }
    if (sendBtn.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 17 MUST NOT stamp data-nexus-ref on Send button");
    }
    if (!res17.viewport || res17.viewport.container !== "messages-thread" || res17.viewport.scroll_percent !== 67) {
      throw new Error(`Test 17 unexpected viewport metrics: ${JSON.stringify(res17.viewport)}`);
    }

    // ── Test 18: Hover-Hidden External Link Preservation & checkVisibility() Filtering ──
    global.window.location.href = origHref;
    const hRoot = new MockNode("html");
    const hBody = hRoot.appendChild(new MockNode("body"));
    const hMain = hBody.appendChild(new MockNode("main"));
    hMain.appendChild(new MockNode("h1", {}, "Senior AI Engineer"));
    hMain.appendChild(new MockNode("p", {}, "Full job description text long enough to exceed priority selector minimum content length easily across this card listing."));
    hMain.appendChild(
      new MockNode("a", { href: "https://jobs.lever.co/acme/123", style: { opacity: "0" } }, "Apply Directly")
    );
    const hiddenModalInput = hMain.appendChild(
      new MockNode("input", {
        type: "text",
        name: "hidden_reg",
        checkVisibility: () => false,
      })
    );
    const visibleInput = hMain.appendChild(new MockNode("input", { type: "text", name: "full_name", required: true }));

    global.document = attachDocumentHelpers(hRoot, "Job Listing", hBody);
    const res18 = evalFunc(20000, true);
    if (!res18.markdown.includes("[Apply Directly](https://jobs.lever.co/acme/123)")) {
      throw new Error("Test 18 failed to preserve opacity-0 hover-hidden external apply link");
    }
    if (hiddenModalInput.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 18 must skip hidden input where checkVisibility() === false");
    }
    if (!visibleInput.getAttribute("data-nexus-ref") || res18.form_stats.empty_required !== 1) {
      throw new Error(`Test 18 unexpected form_stats: ${JSON.stringify(res18.form_stats)}`);
    }

    // ── Test 19: clickElementByRefInFrame (allow Load More, block Send/Delete) & scrollTabViewportInFrame ──
    global.window.location.href = "https://messages.google.com/web/conversations/CghGd93jDh0tWhIBMg";
    global.document = attachDocumentHelpers(msgRoot, "Google Messages", msgBody);
    evalFunc(20000, true);
    const loadRef19 = loadMoreBtn.getAttribute("data-nexus-ref");
    const sendBlockedBtn = msgMain.appendChild(
      new MockNode("button", { type: "button", "data-nexus-ref": "f0_send_blocked" }, "Send")
    );
    const delBlockedBtn = msgMain.appendChild(
      new MockNode("button", { type: "button", "data-nexus-ref": "f0_del_blocked" }, "Delete conversation")
    );
    const okClick = evalClick(loadRef19);
    if (!okClick || okClick.status !== "clicked" || !loadMoreBtn._dispatchedEvents.includes("click")) {
      throw new Error(`Test 19 expected Load More click to succeed: ${JSON.stringify(okClick)}`);
    }
    const blkSend = evalClick("f0_send_blocked");
    const blkDel = evalClick("f0_del_blocked");
    if (blkSend.status !== "blocked" || blkDel.status !== "blocked") {
      throw new Error("Test 19 failed to block Send or Delete button click");
    }
    if (sendBlockedBtn._dispatchedEvents.includes("click") || delBlockedBtn._dispatchedEvents.includes("click")) {
      throw new Error("Test 19 dispatched click on blocked button");
    }

    const scrollRes = await evalScroll("up", 2);
    if (scrollRes.container !== "messages-thread" || !scrollRes.at_top || scrollRes.scroll_percent !== 0) {
      throw new Error(`Test 19 unexpected scroll result: ${JSON.stringify(scrollRes)}`);
    }

    // ── Test 20: v1.4.1 Google Messages Live DOM Polish (Untyped Button, Timestamps, Link Preview & column-reverse) ──
    global.window.location.href = "https://messages.google.com/web/conversations/live-polish";
    const pRoot = new MockNode("html");
    const pBody = pRoot.appendChild(new MockNode("body"));

    // Taller left sidebar scroller (0% at top) containing an untyped `<button>Load more conversations</button>`
    const pNav = pBody.appendChild(
      new MockNode("nav", {
        scrollTop: 0,
        scrollHeight: 3000,
        clientHeight: 600,
        style: { overflowY: "auto" },
      })
    );
    const pConvList = pNav.appendChild(new MockNode("mws-conversations-list"));
    const pConv1 = pConvList.appendChild(new MockNode("mws-conversation-list-item"));
    const pConv1A = pConv1.appendChild(new MockNode("a", { href: "/web/conversations/t1" }));
    pConv1A.appendChild(new MockNode("h2", { "data-e2e-conversation-name": "" }, "Alex Sapienza"));
    pConv1A.appendChild(new MockNode("mws-relative-timestamp", {}, "FridayFri"));
    pConv1A.appendChild(new MockNode("mws-conversation-snippet", {}, "See this"));

    const pConv2 = pConvList.appendChild(new MockNode("mws-conversation-list-item"));
    const pConv2A = pConv2.appendChild(new MockNode("a", { href: "/web/conversations/t2" }));
    pConv2A.appendChild(new MockNode("h2", { "data-e2e-conversation-name": "" }, "Liz"));
    const pTs2 = pConv2A.appendChild(new MockNode("mws-relative-timestamp"));
    pTs2.appendChild(new MockNode("span", { class: "cdk-visually-hidden" }, "Sunday"));
    pTs2.appendChild(new MockNode("span", { "aria-hidden": "true" }, "Sun"));
    pConv2A.appendChild(new MockNode("mws-conversation-snippet", {}, "Joking"));

    // Untyped `<button>` outside `<form>` has HTML5 default `type === "submit"` without an attribute
    const pLoadMoreConvs = pConvList.appendChild(new MockNode("button", {}, "Load more conversations"));
    pLoadMoreConvs.type = "submit";

    // Right thread pane with `<mws-bottom-anchored>` flex `column-reverse` scroller (scrollTop: 0 === visual bottom)
    const pPane = pBody.appendChild(new MockNode("div"));
    pPane.appendChild(new MockNode("h2", { "data-e2e-header-title": "" }, "Kathleen McMahon"));
    const pThreadLoadMore = pPane.appendChild(new MockNode("button", {}, "Load older messages"));
    pThreadLoadMore.type = "submit";

    const pThreadScroller = pPane.appendChild(
      new MockNode("mws-bottom-anchored", {
        scrollTop: 0,
        scrollHeight: 1500,
        clientHeight: 500,
        style: { overflowY: "auto", flexDirection: "column-reverse" },
      })
    );
    const pw1 = pThreadScroller.appendChild(
      new MockNode("mws-message-wrapper", {
        "aria-label": "You said: Check this short",
        "is-outgoing": "true",
      })
    );
    const pw1Content = pw1.appendChild(new MockNode("div", { "data-e2e-message-content": "" }));
    const pw1Text = pw1Content.appendChild(new MockNode("mws-text-message-part"));
    pw1Text.appendChild(new MockNode("a", { href: "https://youtube.com/shorts/abc" }, "https://youtube.com/shorts/abc"));
    const pw1Preview = pw1Content.appendChild(new MockNode("mws-link-preview"));
    pw1Preview.appendChild(new MockNode("a", { href: "https://youtube.com/shorts/abc" }, "Baby Video Preview"));
    pw1Preview.appendChild(new MockNode("img", { src: "https://i.ytimg.com/vi/abc/hqdefault.jpg", width: "120" }));

    // Untyped `<button>` inside `<form>` MUST still be treated as submit and blocked
    const pForm = pPane.appendChild(new MockNode("form"));
    const pFormSubmitBtn = pForm.appendChild(new MockNode("button", {}, "Save draft"));
    pFormSubmitBtn.type = "submit";

    global.document = attachDocumentHelpers(pRoot, "Google Messages", pBody);
    const res20 = evalFunc(20000, true);

    const [sidebarPart, threadPart] = res20.markdown.split("---");
    const convsBtnRef = pLoadMoreConvs.getAttribute("data-nexus-ref");
    const olderMsgsRef = pThreadLoadMore.getAttribute("data-nexus-ref");
    if (!convsBtnRef || !sidebarPart.includes(`\`[Button: Load more conversations, ref=${convsBtnRef}]\``)) {
      throw new Error(`Test 20 expected Load more conversations button with ref inside sidebar: ${sidebarPart}`);
    }
    if (!threadPart || threadPart.includes("Load more conversations")) {
      throw new Error(`Test 20 leaked sidebar pagination button into thread section: ${threadPart}`);
    }
    if (!olderMsgsRef || !threadPart.includes(`\`[Button: Load older messages, ref=${olderMsgsRef}]\``)) {
      throw new Error(`Test 20 expected Load older messages ref in thread section: ${threadPart}`);
    }
    if (pFormSubmitBtn.getAttribute("data-nexus-ref") !== null || res20.markdown.includes("Save draft, ref=")) {
      throw new Error("Test 20 must NOT stamp ref on form-owned untyped submit button");
    }
    if (!sidebarPart.includes("(Friday)") || sidebarPart.includes("FridayFri")) {
      throw new Error(`Test 20 failed to normalize 'FridayFri' timestamp: ${sidebarPart}`);
    }
    if (!sidebarPart.includes("(Sunday)") || sidebarPart.includes("SundaySun")) {
      throw new Error(`Test 20 failed to normalize screen-reader/aria-hidden 'SundaySun' timestamp: ${sidebarPart}`);
    }
    const msgLines = threadPart.split("\n").filter((l) => l.includes("**[You]:**"));
    if (msgLines.length !== 1) {
      throw new Error(`Test 20 unexpected message line count: ${JSON.stringify(msgLines)}`);
    }
    if ((threadPart.match(/\[https:\/\/youtube\.com\/shorts\/abc\]/g) || []).length !== 1) {
      throw new Error(`Test 20 duplicated link-preview URL message body: ${threadPart}`);
    }
    if (res20.media_count !== 0 || threadPart.includes("[Image Attachment")) {
      throw new Error(`Test 20 wrongly treated link-preview thumbnail as MMS attachment: ${threadPart}`);
    }
    if (
      !res20.viewport ||
      res20.viewport.container !== "messages-thread" ||
      res20.viewport.scroll_percent !== 100 ||
      !res20.viewport.at_bottom ||
      res20.viewport.at_top
    ) {
      throw new Error(`Test 20 unexpected column-reverse initial viewport metrics: ${JSON.stringify(res20.viewport)}`);
    }

    pFormSubmitBtn.setAttribute("data-nexus-ref", "f0_form_submit_blocked");
    const convBtnClick = evalClick(convsBtnRef);
    const formSubmitClick = evalClick("f0_form_submit_blocked");
    if (!convBtnClick || convBtnClick.status !== "clicked") {
      throw new Error(`Test 20 failed clicking non-form untyped button: ${JSON.stringify(convBtnClick)}`);
    }
    if (!formSubmitClick || formSubmitClick.status !== "blocked") {
      throw new Error(`Test 20 failed blocking form-owned untyped submit button: ${JSON.stringify(formSubmitClick)}`);
    }

    const crUp = await evalScroll("up", 1);
    if (
      crUp.container !== "messages-thread" ||
      pThreadScroller.scrollTop !== -400 ||
      crUp.scroll_percent !== 60 ||
      pNav.scrollTop !== 0
    ) {
      throw new Error(`Test 20 unexpected column-reverse scroll up result: ${JSON.stringify({ crUp, top: pThreadScroller.scrollTop, navTop: pNav.scrollTop })}`);
    }
    const crTop = await evalScroll("top", 1);
    if (pThreadScroller.scrollTop !== -1000 || crTop.scroll_percent !== 0 || !crTop.at_top) {
      throw new Error(`Test 20 unexpected column-reverse scroll top result: ${JSON.stringify({ crTop, top: pThreadScroller.scrollTop })}`);
    }
    const crBottom = await evalScroll("bottom", 1);
    if (pThreadScroller.scrollTop !== 0 || crBottom.scroll_percent !== 100 || !crBottom.at_bottom) {
      throw new Error(`Test 20 unexpected column-reverse scroll bottom result: ${JSON.stringify({ crBottom, top: pThreadScroller.scrollTop })}`);
    }

    // ── Test 21: MV3 Classic Service Worker importScripts Global-Scope Verification ──
    const swContext = {
      console,
      setTimeout,
      clearTimeout,
      fetch: async () => ({ ok: false }),
      WebSocket: class {},
      navigator: { userAgent: "MockChrome" },
      URL,
      Node: global.Node,
      importScripts: (...files) => {
        for (const f of files) {
          const src = fs.readFileSync(path.join(extDir, f), "utf-8");
          vm.runInContext(src, swContext, { filename: f });
        }
      },
    };
    vm.createContext(swContext);
    vm.runInContext(fs.readFileSync(bgPath, "utf-8"), swContext, { filename: "background.js" });
    for (const fnName of [
      "extractTabMarkdownReadOnly",
      "clickElementByRefInFrame",
      "hoverElementByRefInFrame",
      "scrollTabViewportInFrame",
      "extractStampedMediaBlobsInFrame",
      "fillFormFieldsInFrame",
      "checkSpaDomReadyInFrame",
      "handleReadTabs",
    ]) {
      if (typeof swContext[fnName] !== "function") {
        throw new Error(`Test 21 missing global function '${fnName}' after MV3 importScripts load`);
      }
    }
    const swConsts = vm.runInContext("({ BRIDGE_VERSION, MAX_CLOSE_TABS })", swContext);
    if (swConsts.BRIDGE_VERSION !== "1.9.7" || BRIDGE_VERSION !== "1.9.7" || swConsts.MAX_CLOSE_TABS !== 20) {
      throw new Error(`Test 21 unexpected BRIDGE_VERSION/MAX_CLOSE_TABS: ${JSON.stringify(swConsts)}`);
    }

    // ── Test 22: Read-Only <form method="get"> Submit Exemption vs. Strict Mutation/Sensitive Blocks ──
    const gRoot = new MockNode("html");
    const gBody = gRoot.appendChild(new MockNode("body"));
    const gMain = gBody.appendChild(new MockNode("main"));
    gMain.appendChild(new MockNode("h1", {}, "Library Study Room Availability"));
    gMain.appendChild(
      new MockNode(
        "p",
        {},
        "Filter available library study rooms by date, seat capacity, and branch location across the next seven days using the exposed filter controls below."
      )
    );

    // 22a: Explicit <form method="get"> with benign <input type="submit" value="Apply"> & <button type="submit">Filter</button> -> ALLOWED
    const getForm = gMain.appendChild(new MockNode("form", { method: "GET", id: "views-filter-form", action: "/reserve-room/time" }));
    getForm.appendChild(new MockNode("input", { type: "text", name: "date", value: "2026-12-15" }));
    const getApplyInput = getForm.appendChild(new MockNode("input", { type: "submit", value: "Apply" }));
    const getFilterBtn = getForm.appendChild(new MockNode("button", { type: "submit" }, "Filter"));
    const getResetInput = getForm.appendChild(new MockNode("input", { type: "reset", value: "Reset" }));
    const getBlockedVerbBtn = getForm.appendChild(new MockNode("input", { type: "submit", value: "Submit" }));
    const getDeleteVerbBtn = getForm.appendChild(new MockNode("button", { type: "submit" }, "Delete"));
    const getPostOverrideBtn = getForm.appendChild(
      new MockNode("button", { type: "submit", formmethod: "post" }, "Apply override")
    );
    // External GET submit referencing <form method="get" id="views-filter-form"> via form="..."
    const extGetInput = gMain.appendChild(
      new MockNode("input", { type: "submit", form: "views-filter-form", value: "Search Rooms" })
    );

    // 22b: <form method="post"> -> BLOCKED
    const postForm = gMain.appendChild(new MockNode("form", { method: "post" }));
    const postApplyInput = postForm.appendChild(new MockNode("input", { type: "submit", value: "Apply" }));

    // 22c: <form> omitting `method` attribute -> BLOCKED
    const implicitForm = gMain.appendChild(new MockNode("form"));
    const implicitApplyBtn = implicitForm.appendChild(new MockNode("button", { type: "submit" }, "Apply"));

    // 22d: <form method="get"> containing password or credit card field -> BLOCKED
    const pwGetForm = gMain.appendChild(new MockNode("form", { method: "get" }));
    pwGetForm.appendChild(new MockNode("input", { type: "password", name: "pin" }));
    const pwApplyBtn = pwGetForm.appendChild(new MockNode("input", { type: "submit", value: "Apply" }));

    const ccGetForm = gMain.appendChild(new MockNode("form", { method: "get" }));
    ccGetForm.appendChild(new MockNode("input", { type: "text", autocomplete: "cc-number", name: "card" }));
    const ccApplyBtn = ccGetForm.appendChild(new MockNode("input", { type: "submit", value: "Apply" }));

    global.document = attachDocumentHelpers(gRoot, "LibraryCalendar", gBody);
    gRoot.getElementById = (id) => gRoot.querySelector(`#${id}`);
    global.document.getElementById = gRoot.getElementById;

    const res22 = evalFunc(35000, true);
    const getApplyRef = getApplyInput.getAttribute("data-nexus-ref");
    const getFilterRef = getFilterBtn.getAttribute("data-nexus-ref");
    const extGetRef = extGetInput.getAttribute("data-nexus-ref");

    if (!getApplyRef || !res22.markdown.includes(`[Button: Apply, ref=${getApplyRef}]`)) {
      throw new Error(`Test 22 failed to stamp ref on <form method="get"> <input type="submit" value="Apply">: ${res22.markdown}`);
    }
    if (!getFilterRef || !res22.markdown.includes(`[Button: Filter, ref=${getFilterRef}]`)) {
      throw new Error("Test 22 failed to stamp ref on <form method=\"get\"> <button type=\"submit\">Filter</button>");
    }
    if (!extGetRef || !res22.markdown.includes(`[Button: Search Rooms, ref=${extGetRef}]`)) {
      throw new Error("Test 22 failed to stamp ref on external form='views-filter-form' GET submit");
    }
    for (const [name, blockedNode] of [
      ["reset", getResetInput],
      ["Submit verb", getBlockedVerbBtn],
      ["Delete verb", getDeleteVerbBtn],
      ["formmethod=post", getPostOverrideBtn],
      ["POST form", postApplyInput],
      ["un-methoded form", implicitApplyBtn],
      ["GET form with password", pwApplyBtn],
      ["GET form with cc-number", ccApplyBtn],
    ]) {
      if (blockedNode.getAttribute("data-nexus-ref") !== null) {
        throw new Error(`Test 22 must NOT stamp ref on blocked control: ${name}`);
      }
    }

    // Verify clickElementByRefInFrame clicks safe GET submits and blocks unsafe stamped refs
    const clickGetApply = evalClick(getApplyRef);
    const clickGetFilter = evalClick(getFilterRef);
    const clickExtGet = evalClick(extGetRef);
    if (clickGetApply.status !== "clicked" || clickGetFilter.status !== "clicked" || clickExtGet.status !== "clicked") {
      throw new Error(`Test 22 expected safe GET submits to click: ${JSON.stringify({ clickGetApply, clickGetFilter, clickExtGet })}`);
    }
    postApplyInput.setAttribute("data-nexus-ref", "f0_forced_post");
    pwApplyBtn.setAttribute("data-nexus-ref", "f0_forced_pw");
    getBlockedVerbBtn.setAttribute("data-nexus-ref", "f0_forced_verb");
    if (
      evalClick("f0_forced_post").status !== "blocked" ||
      evalClick("f0_forced_pw").status !== "blocked" ||
      evalClick("f0_forced_verb").status !== "blocked"
    ) {
      throw new Error("Test 22 clickElementByRefInFrame failed to block unsafe submit refs");
    }

    // Verify fillFormFieldsInFrame still strictly blocks stamped GET submit controls
    const fillBlockedGet = evalFillFunc({ [getApplyRef]: "Apply", [getFilterRef]: "Filter" });
    if (fillBlockedGet[getApplyRef].status !== "blocked" || fillBlockedGet[getFilterRef].status !== "blocked") {
      throw new Error(`Test 22 fillFormFieldsInFrame must still block submit refs: ${JSON.stringify(fillBlockedGet)}`);
    }

    // ── Test 23: CSS `selector` Scoping & Error Handling ──
    const sRoot = new MockNode("html");
    const sBody = sRoot.appendChild(new MockNode("body"));
    const sNav = sBody.appendChild(new MockNode("nav", { class: "top-nav" }));
    sNav.appendChild(new MockNode("a", { href: "https://lib.example.org/home" }, "Library Home"));
    const sMain = sBody.appendChild(new MockNode("main"));
    sMain.appendChild(new MockNode("div", { class: "noise-banner" }, "Giant announcement banner text repeated ".repeat(20)));
    const sCal = sMain.appendChild(new MockNode("section", { id: "tuesday-grid", class: "day-card" }));
    sCal.appendChild(new MockNode("h3", {}, "Tue - 12/15"));
    sCal.appendChild(new MockNode("p", {}, "Room 201: 1:00 PM - 3:00 PM Available"));
    const sNested = sCal.appendChild(new MockNode("div", { class: "day-card" }));
    sNested.appendChild(new MockNode("p", {}, "Room 202: Booked"));

    global.document = attachDocumentHelpers(sRoot, "Room Schedule", sBody);
    // Nested `.day-card` inside `#tuesday-grid.day-card` must be deduplicated, noise banner excluded
    const selRes = evalFunc(20000, false, ".day-card", null);
    if (!selRes.markdown.includes("Tue - 12/15") || !selRes.markdown.includes("Room 202: Booked")) {
      throw new Error(`Test 23 selector extraction missing content: ${selRes.markdown}`);
    }
    if (selRes.markdown.includes("Giant announcement banner")) {
      throw new Error("Test 23 selector failed to exclude unselected noise banner");
    }
    if ((selRes.markdown.match(/Room 202: Booked/g) || []).length !== 1) {
      throw new Error("Test 23 failed to deduplicate nested CSS selector matches");
    }
    // Explicit selector targeting <nav> works even though <nav> is normally boilerplate-skipped
    const navSelRes = evalFunc(20000, false, "nav.top-nav", null);
    if (!navSelRes.markdown.includes("Library Home")) {
      throw new Error("Test 23 explicit nav selector failed");
    }
    // Zero-match selector does NOT dump document.body
    const emptySelRes = evalFunc(20000, false, ".does-not-exist", null);
    if (!emptySelRes.markdown.includes("No visible elements matched CSS selector") || emptySelRes.markdown.includes("Giant announcement")) {
      throw new Error(`Test 23 zero-match selector unexpectedly fell back to body: ${emptySelRes.markdown}`);
    }

    // ── Test 24: Pre-Truncation `textFilter` Heading Slicing, GFM Table Header Preservation & Zero-Match Hint ──
    const calRoot = new MockNode("html");
    const calBody = calRoot.appendChild(new MockNode("body"));
    const calMain = calBody.appendChild(new MockNode("main"));
    calMain.appendChild(new MockNode("h1", {}, "Weekly Room Calendar"));
    const dayNames = ["Mon - 12/14", "Tue - 12/15", "Wed - 12/16", "Thu - 12/17", "Fri - 12/18", "Sat - 12/19", "Sun - 12/20"];
    for (const dn of dayNames) {
      calMain.appendChild(new MockNode("h3", {}, dn));
      calMain.appendChild(
        new MockNode("p", {}, `Schedule block for ${dn}: ` + "09:00-10:00 Study Room A Open. ".repeat(35))
      );
    }
    // Add a table section with GFM row matching
    calMain.appendChild(new MockNode("h2", {}, "Room Matrix"));
    const tbl = calMain.appendChild(new MockNode("table"));
    const trHead = tbl.appendChild(new MockNode("tr"));
    trHead.appendChild(new MockNode("th", {}, "Room"));
    trHead.appendChild(new MockNode("th", {}, "Status"));
    const tr1 = tbl.appendChild(new MockNode("tr"));
    tr1.appendChild(new MockNode("td", {}, "Quiet Pod Alpha"));
    tr1.appendChild(new MockNode("td", {}, "Booked"));
    const tr2 = tbl.appendChild(new MockNode("tr"));
    tr2.appendChild(new MockNode("td", {}, "Collaboration Studio 3B"));
    tr2.appendChild(new MockNode("td", {}, "Open 1:00 PM"));

    global.document = attachDocumentHelpers(calRoot, "7-Day Calendar", calBody);
    // Even with tight charBudget=1800, slicing "Sat - 12/19" happens BEFORE truncation so Sat survives intact!
    const satSlice = evalFunc(1800, false, null, "Sat - 12/19");
    if (satSlice.truncated || !satSlice.markdown.includes("### Sat - 12/19") || satSlice.markdown.includes("Mon - 12/14")) {
      throw new Error(`Test 24 pre-truncation heading slice failed: ${JSON.stringify({ truncated: satSlice.truncated, len: satSlice.char_count })}`);
    }
    if (typeof satSlice.unfiltered_char_count !== "number" || satSlice.unfiltered_char_count <= satSlice.char_count) {
      throw new Error("Test 24 missing unfiltered_char_count metadata");
    }
    // Leading `### ` in textFilter matches cleanly
    const tueSlice = evalFunc(5000, false, null, "### Tue - 12/15");
    if (!tueSlice.markdown.includes("### Tue - 12/15") || tueSlice.markdown.includes("Wed - 12/16")) {
      throw new Error("Test 24 heading-prefix textFilter failed");
    }
    // GFM table row fallback keeps table header + separator + enclosing heading
    const rowSlice = evalFunc(5000, false, null, "Collaboration Studio 3B");
    if (!rowSlice.markdown.includes("| Room | Status |") || !rowSlice.markdown.includes("| --- | --- |") || !rowSlice.markdown.includes("Collaboration Studio 3B") || rowSlice.markdown.includes("Quiet Pod Alpha")) {
      throw new Error(`Test 24 GFM table row slice failed: ${rowSlice.markdown}`);
    }
    // Zero-match returns concise diagnostic with available headings
    const missSlice = evalFunc(5000, false, null, "Nonexistent Holiday");
    if (!missSlice.markdown.includes("Available headings:") || !missSlice.markdown.includes("Tue - 12/15")) {
      throw new Error(`Test 24 zero-match heading hint failed: ${missSlice.markdown}`);
    }

    // ── Test 25: Open Shadow DOM Web Components (Katana <kat-checkbox>, Slotted Text, Stale-Ref Cleanup, Deep Fill & Click) ──
    const sdRoot = new MockNode("html");
    const sdBody = sdRoot.appendChild(new MockNode("body"));
    const sdMain = sdBody.appendChild(new MockNode("main"));
    sdMain.appendChild(new MockNode("h1", {}, "Amazon Selling Partner Developer Registration"));
    sdMain.appendChild(
      new MockNode(
        "p",
        {},
        "Select all Seller Partner API roles your organization will access and provide your primary developer contact details below."
      )
    );
    const sdForm = sdMain.appendChild(new MockNode("form", { id: "sp-app-form" }));

    // 25a: <kat-checkbox label="Direct-to-Consumer Orders"> (attribute-labeled open shadowRoot, stale ref pre-stamped)
    const katHost1 = sdForm.appendChild(
      new MockNode("kat-checkbox", { label: "Direct-to-Consumer Orders", checked: false })
    );
    const katSr1 = katHost1.attachShadow({ mode: "open" });
    const katWrap1 = katSr1.appendChild(new MockNode("div", { part: "checkbox-container" }));
    const katInput1 = katWrap1.appendChild(
      new MockNode("input", { type: "checkbox", id: "kat-cb-1", "data-nexus-ref": "f0_stale_99" })
    );
    const katShadowLbl1 = katWrap1.appendChild(new MockNode("label", { for: "kat-cb-1" }));
    katShadowLbl1.appendChild(new MockNode("slot"));

    // 25b: <kat-checkbox aria-label="Amazon Warehousing & Distribution"> wrapped inside empty shadow <label><slot></slot></label>
    const katHost2 = sdForm.appendChild(
      new MockNode("kat-checkbox", { "aria-label": "Amazon Warehousing & Distribution", checked: true })
    );
    const katSr2 = katHost2.attachShadow({ mode: "open" });
    const katWrapLbl2 = katSr2.appendChild(new MockNode("label"));
    const katInput2 = katWrapLbl2.appendChild(new MockNode("input", { type: "checkbox", checked: true }));
    katWrapLbl2.appendChild(new MockNode("slot"));

    // 25c: Slotted light-DOM text on <kat-checkbox> (no label/aria-label attr, nested shadow component)
    const katHost3 = sdForm.appendChild(new MockNode("kat-checkbox", { checked: false }));
    katHost3.appendChild(new MockTextNode("Fulfillment by Amazon (FBA)"));
    const katSr3 = katHost3.attachShadow({ mode: "open" });
    const katInnerHost3 = katSr3.appendChild(new MockNode("kat-checkbox-core"));
    const katInnerSr3 = katInnerHost3.attachShadow({ mode: "open" });
    const katInput3 = katInnerSr3.appendChild(new MockNode("input", { type: "checkbox", checked: false }));

    // 25d: <kat-input label="Developer Contact Email"> & disabled/sensitive shadow guards
    const katTextHost = sdForm.appendChild(new MockNode("kat-input", { label: "Developer Contact Email" }));
    const katTextSr = katTextHost.attachShadow({ mode: "open" });
    const katTextInput = katTextSr.appendChild(new MockNode("input", { type: "email", placeholder: "dev@company.com" }));

    const katDisabledHost = sdForm.appendChild(
      new MockNode("kat-checkbox", { label: "Locked Admin Role", disabled: true })
    );
    const katDisabledSr = katDisabledHost.attachShadow({ mode: "open" });
    const katDisabledInput = katDisabledSr.appendChild(new MockNode("input", { type: "checkbox" }));

    const katCcHost = sdForm.appendChild(
      new MockNode("kat-input", { label: "Credit Card Number", autocomplete: "cc-number" })
    );
    const katCcSr = katCcHost.attachShadow({ mode: "open" });
    const katCcInput = katCcSr.appendChild(new MockNode("input", { type: "text" }));

    // 25e: Custom ARIA switch inside Shadow DOM + Shadow DOM action & blocked submit buttons
    const litSwitchHost = sdForm.appendChild(new MockNode("s-switch", { label: "Enable Sandbox Mode" }));
    const litSwitchSr = litSwitchHost.attachShadow({ mode: "open" });
    const litSwitchEl = litSwitchSr.appendChild(
      new MockNode("div", { role: "switch", "aria-checked": "false", "data-nexus-ref": "f0_stale_switch" })
    );

    const katAddBtnHost = sdForm.appendChild(new MockNode("kat-button", { label: "Add Secondary Contact" }));
    const katAddBtnSr = katAddBtnHost.attachShadow({ mode: "open" });
    const katAddBtn = katAddBtnSr.appendChild(new MockNode("button", { type: "button" }));

    const katSubBtnHost = sdForm.appendChild(new MockNode("kat-button", { label: "Submit Application" }));
    const katSubBtnSr = katSubBtnHost.attachShadow({ mode: "open" });
    const katSubBtn = katSubBtnSr.appendChild(new MockNode("button", { type: "button" }));

    const katRadioHost = sdForm.appendChild(new MockNode("kat-radio", { label: "Private App (Single Seller)" }));
    const katRadioSr = katRadioHost.attachShadow({ mode: "open" });
    const katRadioInput = katRadioSr.appendChild(new MockNode("input", { type: "radio", name: "app_type", checked: false }));

    global.document = attachDocumentHelpers(sdRoot, "Amazon SP Developer Console", sdBody);
    sdRoot.getElementById = (id) => sdRoot.querySelector(`#${id}`);
    global.document.getElementById = sdRoot.getElementById;

    const sdExtract = evalFunc(20000, true);
    const katRef1 = katInput1.getAttribute("data-nexus-ref");
    const katRef2 = katInput2.getAttribute("data-nexus-ref");
    const katRef3 = katInput3.getAttribute("data-nexus-ref");
    const katTextRef = katTextInput.getAttribute("data-nexus-ref");
    const katDisabledRef = katDisabledInput.getAttribute("data-nexus-ref");
    const katCcRef = katCcInput.getAttribute("data-nexus-ref");
    const litSwitchRef = litSwitchEl.getAttribute("data-nexus-ref");
    const katAddBtnRef = katAddBtn.getAttribute("data-nexus-ref");
    const katRadioRef = katRadioInput.getAttribute("data-nexus-ref");

    // Verify stale shadow refs were cleared and replaced cleanly without collisions
    if (!katRef1 || katRef1 === "f0_stale_99" || !katRef1.startsWith("f0_")) {
      throw new Error(`Test 25 failed to clear/re-stamp stale Shadow DOM ref: ${katRef1}`);
    }
    if (!litSwitchRef || litSwitchRef === "f0_stale_switch") {
      throw new Error(`Test 25 failed to clear stale Shadow DOM switch ref: ${litSwitchRef}`);
    }
    if (new Set([katRef1, katRef2, katRef3, katTextRef, litSwitchRef, katAddBtnRef, katRadioRef]).size !== 7) {
      throw new Error("Test 25 produced colliding Shadow DOM ref IDs");
    }

    // Verify shadow-host labels appear inline (not blank `[ ] [ref=...]`) and slotted text is not duplicated
    if (!sdExtract.markdown.includes(`[ ] [ref=${katRef1}] Direct-to-Consumer Orders`)) {
      throw new Error(`Test 25 missing Katana host label attr on checkbox: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`[x] [ref=${katRef2}] Amazon Warehousing & Distribution`)) {
      throw new Error(`Test 25 missing Katana host aria-label on checked checkbox: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`[ ] [ref=${katRef3}] Fulfillment by Amazon (FBA)`)) {
      throw new Error(`Test 25 missing slotted light-DOM label across nested shadowRoot: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`[ ] [ref=${katRadioRef}] Private App (Single Seller)`)) {
      throw new Error(`Test 25 missing Katana host label on radio button: ${sdExtract.markdown}`);
    }
    if ((sdExtract.markdown.match(/Fulfillment by Amazon \(FBA\)/g) || []).length !== 1) {
      throw new Error(`Test 25 duplicated plain slotted label text: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`label="Developer Contact Email"`)) {
      throw new Error(`Test 25 missing shadow-host label on <kat-input>: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`[ ] [ref=${litSwitchRef}] Enable Sandbox Mode`)) {
      throw new Error(`Test 25 missing shadow-host label on ARIA switch: ${sdExtract.markdown}`);
    }
    if (!sdExtract.markdown.includes(`[Button: Add Secondary Contact, ref=${katAddBtnRef}]`)) {
      throw new Error(`Test 25 missing shadow-host label on non-submit button: ${sdExtract.markdown}`);
    }
    if (katSubBtn.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 25 must NOT stamp ref on Shadow DOM 'Submit Application' button");
    }
    if (!sdExtract.has_form_controls || sdExtract.form_stats.total < 5 || sdExtract.form_stats.filled !== 1) {
      throw new Error(`Test 25 unexpected Shadow DOM form_stats: ${JSON.stringify(sdExtract.form_stats)}`);
    }

    // Verify CSS selector scoping traverses open Shadow DOM too
    const sdSel = evalFunc(20000, false, 'input[type="email"]', null);
    if (!sdSel.markdown.includes('label="Developer Contact Email"')) {
      throw new Error(`Test 25 CSS selector failed to match inside Shadow DOM: ${sdSel.markdown}`);
    }

    // Verify fillFormFieldsInFrame resolves Shadow DOM refs, toggles states, emits composed events, and enforces guards
    const sdFillRes = evalFillFunc({
      [katRef1]: true,
      [katRef2]: false,
      [katTextRef]: "api-team@acme.example",
      [litSwitchRef]: true,
      [katDisabledRef]: true,
      [katCcRef]: "4111111111111111",
    });
    if (
      !sdFillRes[katRef1] ||
      sdFillRes[katRef1].status !== "filled" ||
      sdFillRes[katRef1].label !== "Direct-to-Consumer Orders" ||
      katInput1.checked !== true ||
      katHost1.checked !== true
    ) {
      throw new Error(`Test 25 fillFormFieldsInFrame failed on <kat-checkbox> 1: ${JSON.stringify(sdFillRes[katRef1])}`);
    }
    if (
      !sdFillRes[katRef2] ||
      sdFillRes[katRef2].status !== "filled" ||
      katInput2.checked !== false ||
      katHost2.checked !== false
    ) {
      throw new Error(`Test 25 fillFormFieldsInFrame failed to uncheck <kat-checkbox> 2: ${JSON.stringify(sdFillRes[katRef2])}`);
    }
    if (
      !sdFillRes[katTextRef] ||
      sdFillRes[katTextRef].status !== "filled" ||
      katTextInput.value !== "api-team@acme.example"
    ) {
      throw new Error(`Test 25 fillFormFieldsInFrame failed on <kat-input>: ${JSON.stringify(sdFillRes[katTextRef])}`);
    }
    if (
      !sdFillRes[litSwitchRef] ||
      sdFillRes[litSwitchRef].status !== "filled" ||
      litSwitchEl.getAttribute("aria-checked") !== "true"
    ) {
      throw new Error(`Test 25 fillFormFieldsInFrame failed on Shadow DOM switch: ${JSON.stringify(sdFillRes[litSwitchRef])}`);
    }
    if (sdFillRes[katDisabledRef].status !== "blocked" || sdFillRes[katCcRef].status !== "blocked") {
      throw new Error(`Test 25 failed to enforce disabled/sensitive host guards: ${JSON.stringify({ dis: sdFillRes[katDisabledRef], cc: sdFillRes[katCcRef] })}`);
    }
    // Verify composed: true input/change events crossed the shadow boundary onto katHost1 AND light-DOM sdForm
    const host1ComposedTypes = katHost1._dispatchedEventObjects
      .filter((e) => e.bubbles && e.composed)
      .map((e) => e.type);
    const formComposedTypes = sdForm._dispatchedEventObjects
      .filter((e) => e.bubbles && e.composed)
      .map((e) => e.type);
    if (!host1ComposedTypes.includes("input") || !host1ComposedTypes.includes("change")) {
      throw new Error(`Test 25 composed input/change events did not cross shadow boundary to katHost1: ${JSON.stringify(katHost1._dispatchedEventObjects)}`);
    }
    if (!formComposedTypes.includes("input") || !formComposedTypes.includes("change")) {
      throw new Error(`Test 25 composed input/change events did not bubble to light-DOM form: ${JSON.stringify(sdForm._dispatchedEventObjects)}`);
    }
    if (katHost1.getAttribute("data-nexus-filled") !== "true") {
      throw new Error("Test 25 failed to highlight filled shadow host element");
    }

    // Verify clickElementByRefInFrame resolves Shadow DOM refs, toggles with composed events, and blocks host Submit
    katHost3._dispatchedEventObjects = [];
    const katClick3 = evalClick(katRef3);
    if (
      !katClick3 ||
      katClick3.status !== "clicked" ||
      katClick3.label !== "Fulfillment by Amazon (FBA)" ||
      katInput3.checked !== true ||
      katHost3.checked !== true
    ) {
      throw new Error(`Test 25 clickElementByRefInFrame failed on nested <kat-checkbox>: ${JSON.stringify(katClick3)}`);
    }
    const host3ComposedTypes = katHost3._dispatchedEventObjects
      .filter((e) => e.bubbles && e.composed)
      .map((e) => e.type);
    if (!host3ComposedTypes.includes("input") || !host3ComposedTypes.includes("change")) {
      throw new Error(`Test 25 click_ref did not dispatch composed events across nested shadow roots: ${JSON.stringify(katHost3._dispatchedEventObjects)}`);
    }
    const addBtnClick = evalClick(katAddBtnRef);
    if (!addBtnClick || addBtnClick.status !== "clicked" || addBtnClick.label !== "Add Secondary Contact") {
      throw new Error(`Test 25 click_ref failed on Shadow DOM button: ${JSON.stringify(addBtnClick)}`);
    }
    katSubBtn.setAttribute("data-nexus-ref", "f0_forced_shadow_submit");
    const subBtnClick = evalClick("f0_forced_shadow_submit");
    if (!subBtnClick || subBtnClick.status !== "blocked") {
      throw new Error(`Test 25 click_ref failed to block Shadow DOM Submit button: ${JSON.stringify(subBtnClick)}`);
    }

    // Verify MV3 `executeScript({ func })` serialization self-containment via isolated VM execution
    const tabContext = vm.createContext({
      window: global.window,
      document: global.document,
      Node: global.Node,
      Event: global.Event,
      URL,
      console,
    });
    const serExtract = vm.runInContext(`(${evalFunc.toString()})(20000, true)`, tabContext);
    const serRadioRef = katRadioInput.getAttribute("data-nexus-ref");
    const serFill = vm.runInContext(
      `(${evalFillFunc.toString()})(${JSON.stringify({ [serRadioRef]: true })})`,
      tabContext
    );
    const serClick = vm.runInContext(
      `(${evalClick.toString()})(${JSON.stringify(katAddBtn.getAttribute("data-nexus-ref"))})`,
      tabContext
    );
    if (
      !serExtract.markdown.includes(`[ ] [ref=${serRadioRef}] Private App (Single Seller)`) ||
      !serFill[serRadioRef] ||
      serFill[serRadioRef].status !== "filled" ||
      katRadioInput.checked !== true ||
      !serClick ||
      serClick.status !== "clicked"
    ) {
      throw new Error("Test 25 isolated executeScript .toString() serialization check failed");
    }

    // ── Test 26: v1.5.0 Per-Profile Identity Persistence, Live Label Sync & Popup Status ──
    const storageMem = {};
    const sentFrames = [];
    const onMessageListeners = [];
    class MockLiveWs {
      constructor(_url) {
        this.readyState = 1; // WebSocket.OPEN
        queueMicrotask(() => {
          if (typeof this.onopen === "function") this.onopen();
        });
      }
      send(raw) {
        sentFrames.push(JSON.parse(raw));
      }
      close() {
        this.readyState = 3;
      }
    }
    MockLiveWs.OPEN = 1;
    MockLiveWs.CONNECTING = 0;

    const profSwContext = {
      console,
      setTimeout,
      clearTimeout,
      AbortController: global.AbortController,
      fetch: async () => ({ ok: true }),
      WebSocket: MockLiveWs,
      navigator: { userAgent: "MockChrome/1.5.0" },
      URL,
      Node: global.Node,
      chrome: {
        storage: {
          local: {
            get: async (keys) => {
              const out = {};
              for (const k of keys) {
                if (k in storageMem) out[k] = storageMem[k];
              }
              return out;
            },
            set: async (obj) => {
              Object.assign(storageMem, obj);
            },
          },
        },
        tabs: {
          query: async () => [{ id: 101, windowId: 1, index: 0, title: "Availity", url: "https://apps.availity.com", active: true, groupId: -1 }],
        },
        tabGroups: {
          query: async () => [],
        },
        offscreen: {
          createDocument: async () => {},
        },
        runtime: {
          onInstalled: { addListener: () => {} },
          onStartup: { addListener: () => {} },
          onMessage: { addListener: (fn) => onMessageListeners.push(fn) },
        },
      },
      importScripts: (...files) => {
        for (const f of files) {
          const src = fs.readFileSync(path.join(extDir, f), "utf-8");
          vm.runInContext(src, profSwContext, { filename: f });
        }
      },
    };
    vm.createContext(profSwContext);
    vm.runInContext(fs.readFileSync(bgPath, "utf-8"), profSwContext, { filename: "background.js" });

    const id1 = await profSwContext.getOrCreateProfileIdentity();
    const id2 = await profSwContext.getOrCreateProfileIdentity();
    if (!id1.profile_id || id1.profile_id !== id2.profile_id) {
      throw new Error(`Test 26 profile_id not stable across calls: ${JSON.stringify({ id1, id2 })}`);
    }
    if (!id1.profile_label.startsWith("Profile ")) {
      throw new Error(`Test 26 expected default 'Profile <short-id>' label, got: ${id1.profile_label}`);
    }
    if (storageMem.nexus_profile_id !== id1.profile_id) {
      throw new Error("Test 26 failed to persist nexus_profile_id to chrome.storage.local");
    }

    // Trigger socket open + live label update via NEXUS_SET_PROFILE_LABEL message handler
    const listener = onMessageListeners[0];
    if (typeof listener !== "function") {
      throw new Error("Test 26 missing runtime.onMessage listener");
    }
    // Wait briefly for initial connectEndpoint('api') fetch + ws.onopen hello
    await new Promise((r) => setTimeout(r, 40));
    const setResp = await new Promise((resolve) => {
      listener({ type: "NEXUS_SET_PROFILE_LABEL", profile_label: "Mom" }, {}, resolve);
    });
    if (!setResp || !setResp.ok || setResp.profile_label !== "Mom" || storageMem.nexus_profile_label !== "Mom") {
      throw new Error(`Test 26 NEXUS_SET_PROFILE_LABEL failed: ${JSON.stringify(setResp)}`);
    }
    const helloLabels = sentFrames.filter((f) => f.type === "hello").map((f) => f.profile_label);
    if (!helloLabels.includes("Mom")) {
      throw new Error(`Test 26 expected live re-sent hello with 'Mom', got: ${JSON.stringify(sentFrames)}`);
    }

    const popupResp = await new Promise((resolve) => {
      listener({ type: "NEXUS_GET_POPUP_STATUS" }, {}, resolve);
    });
    if (!popupResp || popupResp.profile_id !== id1.profile_id || popupResp.profile_label !== "Mom") {
      throw new Error(`Test 26 NEXUS_GET_POPUP_STATUS missing profile metadata: ${JSON.stringify(popupResp)}`);
    }

    const listedMom = await profSwContext.handleListTabs({});
    if (
      listedMom.profile_id !== id1.profile_id ||
      listedMom.profile_label !== "Mom" ||
      listedMom.tabs[0].profile_label !== "Mom"
    ) {
      throw new Error(`Test 26 handleListTabs missing profile metadata: ${JSON.stringify(listedMom)}`);
    }

    // Blank label resets back to default "Profile <short-id>"
    const resetLabel = await profSwContext.setProfileLabel("   ");
    if (!resetLabel.profile_label.startsWith("Profile ")) {
      throw new Error(`Test 26 blank label did not reset cleanly: ${JSON.stringify(resetLabel)}`);
    }

    // ── Test 27: v1.6.0 Custom SPA Nav Discovery, Hover Flyouts, Non-Semantic Controls & Extended Safety Guards ──
    const spaRoot = new MockNode("html");
    const spaBody = spaRoot.appendChild(new MockNode("body"));
    const spaShell = spaBody.appendChild(new MockNode("div", { class: "app-shell-root" }));

    // Left sidebar outside <main> (NO <nav>, NO <aside>, NO <button> — mirrors Temu Seller Center)
    const spaSidebar = spaShell.appendChild(new MockNode("div", { class: "beast-sideMenu-wrapper" }));
    const spaHomeLink = spaSidebar.appendChild(new MockNode("a", { href: "/home.html" }, "Homepage"));
    const spaProductsDiv = spaSidebar.appendChild(
      new MockNode("div", { class: "sideMenu-item", style: { cursor: "pointer" } })
    );
    spaProductsDiv.appendChild(new MockNode("span", { style: { cursor: "pointer" } }, "Products"));
    const spaCollapsedLabeled = spaSidebar.appendChild(
      new MockNode("div", { class: "sideMenu-icon", title: "Orders", style: { cursor: "pointer" } })
    );
    spaCollapsedLabeled.appendChild(new MockNode("svg"));
    const spaCollapsedUnlabeled = spaSidebar.appendChild(
      new MockNode("div", {
        class: "sideMenu-icon",
        style: { cursor: "pointer" },
        rect: { width: 40, height: 40, left: 4, top: 120 },
      })
    );
    spaCollapsedUnlabeled.appendChild(new MockNode("svg"));
    const spaBlockedLogout = spaSidebar.appendChild(
      new MockNode("a", { href: "/logout.html" }, "Log out")
    );

    // Main content pane with zero native <button> elements
    const spaMain = spaShell.appendChild(new MockNode("div", { role: "main" }));
    spaMain.appendChild(new MockNode("h1", {}, "Seller Dashboard"));
    spaMain.appendChild(
      new MockNode(
        "p",
        {},
        "Overview of store performance, urgent inventory tasks, and listing health metrics across active SKUs and fulfillment queues. Review out-of-stock SKUs carefully before making manual changes in Seller Center."
      )
    );

    // Filter tabs wrapper inheriting cursor:pointer — outer wrapper MUST NOT swallow inner tabs
    const tabBar = spaMain.appendChild(new MockNode("div", { class: "filter-tabs", style: { cursor: "pointer" } }));
    const tabAll = tabBar.appendChild(new MockNode("div", { role: "tab", "aria-selected": "true" }, "All"));
    const tabAlerts = tabBar.appendChild(new MockNode("span", { style: { cursor: "pointer" } }, "Priority alerts"));
    const tabTree = spaMain.appendChild(
      new MockNode("div", { role: "treeitem", "aria-expanded": "false" }, "Catalog Group")
    );
    const accDetails = spaMain.appendChild(new MockNode("details"));
    const accSummary = accDetails.appendChild(new MockNode("summary", {}, "Inventory Tips"));

    // Non-native dashboard action button vs. large clickable product card (card MUST NOT be collapsed to a single ref)
    const viewDetailsRoleBtn = spaMain.appendChild(new MockNode("div", { role: "button" }, "View details"));
    const productCard = spaMain.appendChild(
      new MockNode("div", { style: { cursor: "pointer" }, rect: { width: 280, height: 220 } })
    );
    productCard.appendChild(new MockNode("p", {}, "Stainless Travel Mug 20oz"));
    productCard.appendChild(new MockNode("span", {}, "$24.99"));

    // Pagination controls (disabled Prev skipped; page 2 and Next stamped)
    const pager = spaMain.appendChild(new MockNode("div", { class: "ant-pagination" }));
    const pagePrevDisabled = pager.appendChild(
      new MockNode("div", { role: "button", "aria-disabled": "true" }, "Prev")
    );
    const page2 = pager.appendChild(new MockNode("li", { style: { cursor: "pointer" } }, "2"));
    const pageNext = pager.appendChild(new MockNode("span", { style: { cursor: "pointer" } }, "Next"));

    // Collapsed sidebar Expand toggle living inside <main> bottom (no role, no expand class, CSS cursor:pointer)
    const expandToggle = spaMain.appendChild(new MockNode("div", { style: { cursor: "pointer" } }, "Expand"));

    // Strict safety blocklist controls (Save, Submit, Publish, Unpublish, Relist, Re-list, Appeal, Payment, Pay now, Delete, aria-label bypass, class icon-only)
    const blockedSpecs = [
      ["div", { role: "button" }, "Save"],
      ["div", { role: "button" }, "Save changes"],
      ["div", { role: "button" }, "Submit"],
      ["span", { style: { cursor: "pointer" } }, "Publish"],
      ["span", { style: { cursor: "pointer" } }, "Unpublish"],
      ["div", { role: "button" }, "Relist"],
      ["div", { role: "button" }, "Re-list item"],
      ["div", { role: "button" }, "Appeal"],
      ["div", { role: "button" }, "Payment"],
      ["div", { role: "button" }, "Pay now"],
      ["div", { role: "button" }, "Delete"],
      ["div", { role: "button", "aria-label": "Delete listing" }, "×"],
      ["div", { role: "button", class: "save-btn", title: "Save row" }, ""],
    ];
    const blockedNodes = blockedSpecs.map(([tag, attrs, txt]) => spaMain.appendChild(new MockNode(tag, attrs, txt)));

    // Mounted hover-flyout submenu rendered in an absolute <body> portal outside <main>
    const flyoutMenu = spaBody.appendChild(
      new MockNode("div", {
        role: "menu",
        "aria-label": "Products submenu",
        style: { position: "absolute" },
      })
    );
    const manageProductsItem = flyoutMenu.appendChild(
      new MockNode("div", { role: "menuitem" }, "Manage products")
    );
    const blockedMenuRelist = flyoutMenu.appendChild(
      new MockNode("div", { role: "menuitem" }, "Relist product")
    );

    // Sensitive password input for hover_ref safety check
    const spaPwInput = spaMain.appendChild(
      new MockNode("input", { type: "password", "data-nexus-ref": "f0_pw_hover_block" })
    );

    global.window.location.href = "https://seller.temu.com/home.html";
    global.document = attachDocumentHelpers(spaRoot, "Temu | Home", spaBody);
    const res27 = evalFunc(35000, true);

    // 27a: Sidebar chrome outside <main> is surfaced under ## Navigation & Sidebar Controls with refs
    if (!res27.markdown.includes("## Navigation & Sidebar Controls")) {
      throw new Error(`Test 27 missing Navigation & Sidebar Controls section: ${res27.markdown}`);
    }
    const homeRef = spaHomeLink.getAttribute("data-nexus-ref");
    const prodRef = spaProductsDiv.getAttribute("data-nexus-ref");
    const ordersRef = spaCollapsedLabeled.getAttribute("data-nexus-ref");
    const iconRef = spaCollapsedUnlabeled.getAttribute("data-nexus-ref");
    if (!homeRef || !res27.markdown.includes(`[Homepage](https://seller.temu.com/home.html) \`[ref=${homeRef}]\``)) {
      throw new Error(`Test 27 missing Homepage nav link ref: ${res27.markdown}`);
    }
    if (!prodRef || !res27.markdown.includes(`ref=${prodRef}`)) {
      throw new Error(`Test 27 missing non-semantic Products nav item ref: ${res27.markdown}`);
    }
    if (!ordersRef || !res27.markdown.includes(`Orders`)) {
      throw new Error(`Test 27 missing tooltip-labeled collapsed rail icon 'Orders': ${res27.markdown}`);
    }
    if (!iconRef || !res27.markdown.includes(`[IconNav: (unlabeled icon — use hover_ref to inspect), ref=${iconRef}]`)) {
      throw new Error(`Test 27 missing unlabeled compact rail icon ref: ${res27.markdown}`);
    }
    if (spaBlockedLogout.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 27 MUST NOT stamp ref on 'Log out' sidebar link");
    }

    // 27b: Filter tabs, treeitem, summary accordion, role=button, pagination, Expand toggle — zero wrapper swallow
    if (tabBar.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 27 outer filter-tabs container must NOT swallow child tab refs");
    }
    if (productCard.getAttribute("data-nexus-ref") !== null || !res27.markdown.includes("Stainless Travel Mug 20oz")) {
      throw new Error("Test 27 tall/block product card must NOT be collapsed into a single clickable ref");
    }
    const tabAllRef = tabAll.getAttribute("data-nexus-ref");
    const tabAlertsRef = tabAlerts.getAttribute("data-nexus-ref");
    const tabTreeRef = tabTree.getAttribute("data-nexus-ref");
    const accRef = accSummary.getAttribute("data-nexus-ref");
    const viewDetailsRef = viewDetailsRoleBtn.getAttribute("data-nexus-ref");
    const page2Ref = page2.getAttribute("data-nexus-ref");
    const pageNextRef = pageNext.getAttribute("data-nexus-ref");
    const expandRef = expandToggle.getAttribute("data-nexus-ref");
    if (!tabAllRef || !res27.markdown.includes(`[Tab: All, selected, ref=${tabAllRef}]`)) {
      throw new Error(`Test 27 missing selected tab ref: ${res27.markdown}`);
    }
    if (!tabAlertsRef || !res27.markdown.includes(`[Tab: Priority alerts, ref=${tabAlertsRef}]`)) {
      throw new Error(`Test 27 missing cursor:pointer span tab ref: ${res27.markdown}`);
    }
    if (!tabTreeRef || !res27.markdown.includes(`[TreeItem: Catalog Group, collapsed, ref=${tabTreeRef}]`)) {
      throw new Error(`Test 27 missing treeitem collapsed ref: ${res27.markdown}`);
    }
    if (!accRef || !res27.markdown.includes(`[Accordion: Inventory Tips, collapsed, ref=${accRef}]`)) {
      throw new Error(`Test 27 missing summary accordion ref: ${res27.markdown}`);
    }
    if (!viewDetailsRef || !res27.markdown.includes(`[Button: View details, ref=${viewDetailsRef}]`)) {
      throw new Error(`Test 27 missing role=button View details ref: ${res27.markdown}`);
    }
    if (pagePrevDisabled.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 27 disabled Prev pagination button must NOT get a ref");
    }
    if (!page2Ref || !pageNextRef || !res27.markdown.includes(`[Pagination: Next, ref=${pageNextRef}]`)) {
      throw new Error(`Test 27 missing pagination refs: ${res27.markdown}`);
    }
    if (!expandRef || !res27.markdown.includes(`[Toggle: Expand, ref=${expandRef}]`)) {
      throw new Error(`Test 27 missing Expand toggle ref: ${res27.markdown}`);
    }

    // 27c: Hover-flyout submenu portal extracted under ## Active Menus & Popovers
    const manageRef = manageProductsItem.getAttribute("data-nexus-ref");
    if (!res27.markdown.includes("## Active Menus & Popovers") || !manageRef || !res27.markdown.includes(`[MenuItem: Manage products, ref=${manageRef}]`)) {
      throw new Error(`Test 27 missing absolute portal flyout submenu ref: ${res27.markdown}`);
    }
    if (blockedMenuRelist.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 27 MUST NOT stamp ref on 'Relist product' menuitem");
    }

    // 27d: Extended safety blocklist — NONE stamped AND forced click_ref returns blocked without firing .click()
    blockedNodes.forEach((bn, idx) => {
      if (bn.getAttribute("data-nexus-ref") !== null) {
        throw new Error(`Test 27 stamped forbidden control #${idx}: ${blockedSpecs[idx][2] || blockedSpecs[idx][1]["aria-label"] || blockedSpecs[idx][1].title}`);
      }
      bn.setAttribute("data-nexus-ref", `f0_forced_blk_${idx}`);
      const cRes = evalClick(`f0_forced_blk_${idx}`);
      if (!cRes || cRes.status !== "blocked" || bn._dispatchedEvents.includes("click")) {
        throw new Error(`Test 27 click_ref failed to block forbidden control #${idx}: ${JSON.stringify(cRes)}`);
      }
    });

    // 27e: Safe click_ref succeeds on Expand toggle & Manage products menuitem; fill_form blocks nav/tab/role buttons
    const expClick = evalClick(expandRef);
    const mgrClick = evalClick(manageRef);
    if (expClick.status !== "clicked" || mgrClick.status !== "clicked") {
      throw new Error(`Test 27 expected safe clicks to succeed: ${JSON.stringify({ expClick, mgrClick })}`);
    }
    const fillBlockedNav = evalFillFunc({
      [homeRef]: "x",
      [tabAllRef]: "x",
      [viewDetailsRef]: "x",
      [manageRef]: "x",
      [accRef]: "x",
    });
    for (const k of [homeRef, tabAllRef, viewDetailsRef, manageRef, accRef]) {
      if (!fillBlockedNav[k] || fillBlockedNav[k].status !== "blocked") {
        throw new Error(`Test 27 fill_form must block non-input ref ${k}: ${JSON.stringify(fillBlockedNav[k])}`);
      }
    }

    // 27f: hoverElementByRefInFrame dispatches pointer/mouse events on safe nav item & blocks password/disabled
    spaProductsDiv._dispatchedEvents = [];
    const hovOk = evalHover(prodRef);
    for (const evtName of ["pointerenter", "pointerover", "mouseenter", "mouseover", "mousemove"]) {
      if (!spaProductsDiv._dispatchedEvents.includes(evtName)) {
        throw new Error(`Test 27 hover_ref missing '${evtName}' event: ${JSON.stringify(spaProductsDiv._dispatchedEvents)}`);
      }
    }
    if (!hovOk || hovOk.status !== "hovered") {
      throw new Error(`Test 27 hover_ref unexpected outcome: ${JSON.stringify(hovOk)}`);
    }
    spaPwInput.setAttribute("data-nexus-ref", "f0_pw_hover_block");
    pagePrevDisabled.setAttribute("data-nexus-ref", "f0_dis_hover_block");
    if (evalHover("f0_pw_hover_block").status !== "blocked" || evalHover("f0_dis_hover_block").status !== "blocked") {
      throw new Error("Test 27 hover_ref failed to block password or disabled element");
    }

    // Isolated executeScript .toString() serialization check for hoverElementByRefInFrame
    const hoverCtx = vm.createContext({
      window: global.window,
      document: global.document,
      Node: global.Node,
      Event: global.Event,
      console,
    });
    const serHover = vm.runInContext(
      `(${evalHover.toString()})(${JSON.stringify(prodRef)})`,
      hoverCtx
    );
    if (!serHover || serHover.status !== "hovered") {
      throw new Error(`Test 27 isolated executeScript serialization failed for hoverElementByRefInFrame: ${JSON.stringify(serHover)}`);
    }

    const { extractStampedMediaBlobsInFrame } = require(tabActionsPath);

    // ── Test 28: v1.7.0 Table Group Rows, Modal/Primary Media, Embedded PDF Viewers & Safe Search Trigger ──
    const v17Body = new MockNode("body");
    const v17Header = v17Body.appendChild(new MockNode("header"));
    const headerLogoImg = v17Header.appendChild(
      new MockNode("img", { src: "https://www.buildinglink.com/logo.png", width: "200", height: "80", alt: "Logo" })
    );
    const v17Main = v17Body.appendChild(new MockNode("main"));

    // 28a: Table with Kendo grouping row, aria-expanded row, pointer toggle cell, ordinary row, and blocked payment row
    const docTable = v17Main.appendChild(new MockNode("table"));
    const hdrRow = docTable.appendChild(new MockNode("tr"));
    hdrRow.appendChild(new MockNode("th", {}, "Document"));
    hdrRow.appendChild(new MockNode("th", {}, "Action"));

    const kendoGroupRow = docTable.appendChild(new MockNode("tr", { class: "k-grouping-row" }));
    const kendoTd = kendoGroupRow.appendChild(new MockNode("td", { colspan: "2" }));
    const kendoIcon = kendoTd.appendChild(new MockNode("a", { class: "k-icon k-i-expand", href: "#" }));
    kendoTd.appendChild(new MockNode("span", {}, "Building Documents (22)"));

    const ariaGroupRow = docTable.appendChild(new MockNode("tr", { "aria-expanded": "false" }));
    ariaGroupRow.appendChild(new MockNode("td", {}, "News from the Board (9)"));
    ariaGroupRow.appendChild(new MockNode("td", {}, "9"));

    const ptrGroupRow = docTable.appendChild(new MockNode("tr"));
    const ptrTd = ptrGroupRow.appendChild(
      new MockNode("td", { style: { cursor: "pointer" } }, "▸ Bylaws (4)")
    );
    ptrGroupRow.appendChild(new MockNode("td", {}, "4"));

    const normalRow = docTable.appendChild(new MockNode("tr"));
    const normalCell = normalRow.appendChild(new MockNode("td", {}, "Annual Meeting Minutes"));
    const dlCell = normalRow.appendChild(new MockNode("td"));
    const tablePdfLink = dlCell.appendChild(
      new MockNode("a", {
        href: "/files/2026-budget.pdf",
        download: "2026-Budget.pdf",
      }, "Download PDF")
    );

    const blockedGroupRow = docTable.appendChild(new MockNode("tr", { class: "k-grouping-row", "aria-expanded": "false" }));
    const blockedGroupTd = blockedGroupRow.appendChild(new MockNode("td", { colspan: "2" }, "Payment History (4)"));
    const blockedBtnGroupRow = docTable.appendChild(new MockNode("tr", { class: "k-grouping-row" }));
    const blockedBtnTd = blockedBtnGroupRow.appendChild(new MockNode("td", { colspan: "2" }));
    const blockedDeleteIcon = blockedBtnTd.appendChild(
      new MockNode("a", { class: "k-icon k-i-expand delete-btn", href: "#" }, "Old Files (2)")
    );

    // 28b: Modal/lightbox & primary content media vs. tiny icon / avatar / unstated primary img
    const primaryBigImg = v17Main.appendChild(
      new MockNode("img", {
        src: "https://www.buildinglink.com/hero-notice.png",
        alt: "Building Lobby Renovation",
        rect: { left: 0, top: 0, width: 400, height: 300 },
      })
    );
    const primarySmallIcon = v17Main.appendChild(
      new MockNode("img", {
        src: "https://www.buildinglink.com/icon.png",
        rect: { left: 0, top: 0, width: 24, height: 24 },
      })
    );
    const primaryAvatar = v17Main.appendChild(
      new MockNode("img", {
        src: "https://www.buildinglink.com/avatar.png",
        class: "user-avatar",
        rect: { left: 0, top: 0, width: 200, height: 200 },
      })
    );
    const primaryNoSize = v17Main.appendChild(
      new MockNode("img", { src: "https://www.buildinglink.com/mystery.png" })
    );

    // Image-only [role="dialog"] modal with zero explicit dimensions (short rawContent < 20 chars)
    const noticeDialog = v17Body.appendChild(new MockNode("div", { role: "dialog", "aria-label": "IMPORTANT PLUMBING NOTICE" }));
    const modalNoticeImg = noticeDialog.appendChild(
      new MockNode("img", {
        src: "data:image/png;base64," + Buffer.alloc(1200, 65).toString("base64"),
        alt: "Plumbing Notice",
      })
    );
    const modalTinyClose = noticeDialog.appendChild(
      new MockNode("img", { src: "https://www.buildinglink.com/close.png", width: "24", height: "24" })
    );

    // Non-ARIA lightbox portal
    const lightboxDiv = v17Body.appendChild(new MockNode("div", { class: "image-lightbox-overlay" }));
    const lightboxImg = lightboxDiv.appendChild(
      new MockNode("img", {
        src: "https://www.buildinglink.com/lightbox-full.jpg",
        rect: { left: 0, top: 0, width: 640, height: 480 },
      })
    );

    // 28c: Embedded document / blob viewers + blocked tracker/javascript/1x1 iframes
    const pdfEmbed = v17Main.appendChild(
      new MockNode("embed", {
        type: "application/pdf",
        src: "blob:https://www.buildinglink.com/pdf-uuid-1234",
      })
    );
    const pdfObj = v17Main.appendChild(
      new MockNode("object", {
        type: "application/pdf",
        data: "/api/docs/house-rules.pdf",
      })
    );
    const viewerIframe = v17Main.appendChild(
      new MockNode("iframe", {
        src: "https://www.buildinglink.com/viewer?doc=1234",
        title: "Document Viewer",
        rect: { left: 0, top: 0, width: 800, height: 600 },
      })
    );
    const captchaIframe = v17Main.appendChild(
      new MockNode("iframe", { src: "https://www.google.com/recaptcha/api2/anchor" })
    );
    const jsIframe = v17Main.appendChild(
      new MockNode("iframe", { src: "javascript:alert(1)" })
    );
    const tinyPixelIframe = v17Main.appendChild(
      new MockNode("iframe", { src: "https://www.buildinglink.com/pixel.html", width: "1", height: "1" })
    );

    // 28d: Search inputs for safe client-side Enter trigger tests
    const spaSearchInput = v17Main.appendChild(
      new MockNode("input", { type: "search", placeholder: "Search documents" })
    );
    const spaPlaceholderSearch = v17Main.appendChild(
      new MockNode("input", { type: "text", placeholder: "Search library document text" })
    );
    const spaSearchboxRole = v17Main.appendChild(
      new MockNode("input", { type: "text", role: "searchbox", "aria-label": "Filter rows" })
    );
    const safeGetForm = v17Main.appendChild(new MockNode("form", { method: "get", action: "/search" }));
    const safeGetSearch = safeGetForm.appendChild(new MockNode("input", { type: "search", name: "q" }));

    const v17PostForm = v17Main.appendChild(new MockNode("form", { method: "post", action: "/search" }));
    const postSearch = v17PostForm.appendChild(new MockNode("input", { type: "search", name: "q" }));
    const noMethodForm = v17Main.appendChild(new MockNode("form", { action: "/search" }));
    const noMethodSearch = noMethodForm.appendChild(new MockNode("input", { type: "search", name: "q" }));
    const nonSearchInput = v17Main.appendChild(new MockNode("input", { type: "text", placeholder: "Full Name" }));
    const mutatingCtxSearch = v17Main.appendChild(
      new MockNode("input", { type: "text", placeholder: "Search payment invoices" })
    );
    const mutatingHandlerSearch = v17Main.appendChild(
      new MockNode("input", { type: "search", onkeydown: "submitPostForm()" })
    );
    const sensGetForm = v17Main.appendChild(new MockNode("form", { method: "get" }));
    const sensGetSearch = sensGetForm.appendChild(new MockNode("input", { type: "search", name: "q" }));
    sensGetForm.appendChild(new MockNode("input", { type: "password", name: "pw" }));
    const searchTextarea = v17Main.appendChild(new MockNode("textarea", { placeholder: "Search notes" }));

    const v17Root = new MockNode("html");
    v17Root.appendChild(v17Body);
    global.window.location.href = "https://www.buildinglink.com/documents-dashboard/resident/view-document/abcd-1234";
    global.document = attachDocumentHelpers(v17Root, "BuildingLink | Documents", v17Body);
    global.document.contentType = "text/html";

    const res28 = evalFunc(35000, true);

    // Assert Upgrade 1: Table group rows
    const kendoRef = kendoIcon.getAttribute("data-nexus-ref");
    const ariaRowRef = ariaGroupRow.getAttribute("data-nexus-ref");
    const ptrCellRef = ptrTd.getAttribute("data-nexus-ref");
    if (!kendoRef || !res28.markdown.includes(`[Toggle: Building Documents (22), collapsed, ref=${kendoRef}]`)) {
      throw new Error(`Test 28a missing Kendo grouping row ref: ${res28.markdown}`);
    }
    if (!ariaRowRef || !res28.markdown.includes(`[Toggle: News from the Board (9), collapsed, ref=${ariaRowRef}]`)) {
      throw new Error(`Test 28a missing aria-expanded row ref: ${res28.markdown}`);
    }
    if (!ptrCellRef || !res28.markdown.includes(`[Toggle: ▸ Bylaws (4), collapsed, ref=${ptrCellRef}]`)) {
      throw new Error(`Test 28a missing pointer td toggle ref: ${res28.markdown}`);
    }
    if (normalRow.getAttribute("data-nexus-ref") !== null || normalCell.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 28a ordinary table data row MUST NOT be stamped");
    }
    if (blockedGroupRow.getAttribute("data-nexus-ref") !== null || blockedGroupTd.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 28a Payment History grouping row MUST NOT be stamped");
    }
    if (blockedDeleteIcon.getAttribute("data-nexus-ref") !== null) {
      throw new Error("Test 28a delete-btn grouping icon MUST NOT be stamped");
    }
    blockedGroupRow.setAttribute("data-nexus-ref", "f0_blk_tbl_1");
    if (evalClick("f0_blk_tbl_1").status !== "blocked") {
      throw new Error("Test 28a forced click_ref on Payment History row MUST be blocked");
    }
    if (evalClick(kendoRef).status !== "clicked") {
      throw new Error("Test 28a safe click_ref on Kendo expand icon failed");
    }

    // Assert Upgrade 2: Modal / lightbox / primary content media stamping
    if (!modalNoticeImg.getAttribute("data-nexus-media-id") || modalNoticeImg.getAttribute("data-nexus-media-priority") !== "modal") {
      throw new Error("Test 28b failed to stamp modal image with priority='modal'");
    }
    if (!res28.markdown.includes("IMPORTANT PLUMBING NOTICE") || !res28.markdown.includes("Plumbing Notice")) {
      throw new Error(`Test 28b image-only dialog modal was dropped: ${res28.markdown}`);
    }
    if (!lightboxImg.getAttribute("data-nexus-media-id") || !primaryBigImg.getAttribute("data-nexus-media-id")) {
      throw new Error("Test 28b failed to stamp lightbox or large primary content image");
    }
    for (const [label, el] of [
      ["headerLogoImg", headerLogoImg],
      ["primarySmallIcon", primarySmallIcon],
      ["primaryAvatar", primaryAvatar],
      ["primaryNoSize", primaryNoSize],
      ["modalTinyClose", modalTinyClose],
    ]) {
      if (el.getAttribute("data-nexus-media-id") !== null) {
        throw new Error(`Test 28b wrongly stamped ${label}`);
      }
    }

    // Assert Upgrade 3: Embedded document / blob viewer + table download link + negative filters
    if (!res28.markdown.includes("## Embedded Documents & Viewers")) {
      throw new Error(`Test 28c missing Embedded Documents & Viewers section: ${res28.markdown}`);
    }
    if (!Array.isArray(res28.embedded_documents) || res28.embedded_documents.length !== 3) {
      throw new Error(`Test 28c expected exactly 3 embedded_documents, got: ${JSON.stringify(res28.embedded_documents)}`);
    }
    if (!pdfEmbed.getAttribute("data-nexus-media-id") || pdfEmbed.getAttribute("data-nexus-media-kind") !== "document") {
      throw new Error("Test 28c failed to stamp blob PDF <embed> as document media");
    }
    if (!pdfObj.getAttribute("data-nexus-media-id") || !viewerIframe.getAttribute("data-nexus-media-id")) {
      throw new Error("Test 28c failed to stamp PDF <object> or /view-document/ <iframe>");
    }
    if (
      res28.embedded_documents.some((d) => /recaptcha|javascript:|pixel\.html/i.test(d.url)) ||
      captchaIframe.getAttribute("data-nexus-media-id") !== null ||
      jsIframe.getAttribute("data-nexus-media-id") !== null ||
      tinyPixelIframe.getAttribute("data-nexus-media-id") !== null
    ) {
      throw new Error("Test 28c failed to exclude tracker/captcha/javascript/1x1 iframes");
    }
    if (!res28.markdown.includes("https://www.buildinglink.com/files/2026-budget.pdf") || !tablePdfLink.getAttribute("data-nexus-ref")) {
      throw new Error(`Test 28c table download PDF link lost: ${res28.markdown}`);
    }

    // Top-level application/pdf detection
    const pdfDocBody = new MockNode("body");
    const pdfDocRoot = new MockNode("html");
    pdfDocRoot.appendChild(pdfDocBody);
    global.window.location.href = "https://www.buildinglink.com/docs/notice.pdf";
    global.document = attachDocumentHelpers(pdfDocRoot, "Notice PDF", pdfDocBody);
    global.document.contentType = "application/pdf";
    const resPdfTop = evalFunc(5000, false);
    if (!resPdfTop.embedded_documents || resPdfTop.embedded_documents[0].url !== "https://www.buildinglink.com/docs/notice.pdf") {
      throw new Error(`Test 28c top-level PDF route not surfaced: ${JSON.stringify(resPdfTop)}`);
    }

    // Restore v17 doc and verify extractStampedMediaBlobsInFrame ordering, data URI decoding, PDF <1024 byte floor & error reporting
    global.window.location.href = "https://www.buildinglink.com/documents-dashboard/resident/view-document/abcd-1234";
    global.document = attachDocumentHelpers(v17Root, "BuildingLink | Documents", v17Body);
    global.document.contentType = "text/html";
    const tinyPdfDataNode = v17Main.appendChild(
      new MockNode("embed", {
        type: "application/pdf",
        src: "data:application/pdf;base64," + Buffer.from("%PDF-1.4\n" + "x".repeat(120)).toString("base64"),
        "data-nexus-media-id": "media_pdf_small",
        "data-nexus-media-kind": "document",
      })
    );
    const origFetch = global.fetch;
    global.fetch = async (url) => {
      if (String(url).includes("hero-notice.png")) {
        throw new Error("CORS blocked");
      }
      if (String(url).includes("pdf-uuid-1234")) {
        const pdfBytes = Buffer.from("%PDF-1.4\n" + "A".repeat(200));
        return { ok: true, status: 200, blob: async () => ({ type: "application/pdf", size: pdfBytes.length, arrayBuffer: async () => pdfBytes.buffer.slice(pdfBytes.byteOffset, pdfBytes.byteOffset + pdfBytes.byteLength) }) };
      }
      return { ok: false, status: 403 };
    };
    const mediaResWithErr = await extractStampedMediaBlobsInFrame(8, 15 * 1024 * 1024, true);
    const mediaResArr = await extractStampedMediaBlobsInFrame(8, 15 * 1024 * 1024, false);
    global.fetch = origFetch;
    if (!Array.isArray(mediaResArr)) {
      throw new Error("Test 28b backward-compat extractStampedMediaBlobsInFrame must return Array when includeErrors=false");
    }
    const capturedIds = mediaResWithErr.items.map((i) => i.media_id);
    if (!capturedIds.includes("media_pdf_small") || !capturedIds.includes(modalNoticeImg.getAttribute("data-nexus-media-id")) || !capturedIds.includes(pdfEmbed.getAttribute("data-nexus-media-id"))) {
      throw new Error(`Test 28b/c missing expected media/document captures: ${JSON.stringify(mediaResWithErr)}`);
    }
    if (mediaResWithErr.items[0].kind !== "document") {
      throw new Error(`Test 28b/c document media must be prioritized ahead of primary images: ${JSON.stringify(mediaResWithErr.items)}`);
    }
    if (!mediaResWithErr.errors.some((e) => /CORS blocked/i.test(e.reason))) {
      throw new Error(`Test 28b/c expected CORS failure diagnostic in errors: ${JSON.stringify(mediaResWithErr.errors)}`);
    }
    void tinyPdfDataNode;

    // Assert Upgrade 4: Safe client-side search trigger + negative safety tests + default fill-only + VM serialization
    const searchRefs = {
      [spaSearchInput.getAttribute("data-nexus-ref")]: "plumbing",
      [spaPlaceholderSearch.getAttribute("data-nexus-ref")]: "elevator",
      [spaSearchboxRole.getAttribute("data-nexus-ref")]: "bylaws",
      [safeGetSearch.getAttribute("data-nexus-ref")]: "budget",
      [postSearch.getAttribute("data-nexus-ref")]: "post test",
      [noMethodSearch.getAttribute("data-nexus-ref")]: "nomethod",
      [nonSearchInput.getAttribute("data-nexus-ref")]: "Alice",
      [mutatingCtxSearch.getAttribute("data-nexus-ref")]: "visa",
      [mutatingHandlerSearch.getAttribute("data-nexus-ref")]: "bad",
      [sensGetSearch.getAttribute("data-nexus-ref")]: "secret",
      [searchTextarea.getAttribute("data-nexus-ref")]: "notes",
    };

    // Default (no submit_search): zero Enter events anywhere
    const defaultFillOut = evalFillFunc({ [spaSearchInput.getAttribute("data-nexus-ref")]: "plumbing" });
    if (defaultFillOut[spaSearchInput.getAttribute("data-nexus-ref")].search_triggered !== undefined || spaSearchInput._dispatchedEvents.includes("keydown")) {
      throw new Error("Test 28d default fillFormFieldsInFrame must NOT dispatch Enter when submit_search is omitted");
    }

    for (const el of [
      spaSearchInput, spaPlaceholderSearch, spaSearchboxRole, safeGetSearch,
      postSearch, noMethodSearch, nonSearchInput, mutatingCtxSearch, mutatingHandlerSearch, sensGetSearch, searchTextarea,
    ]) {
      el._dispatchedEvents = [];
    }
    const trigOut = evalFillFunc(searchRefs, { submit_search: true });

    for (const safeEl of [spaSearchInput, spaPlaceholderSearch, spaSearchboxRole, safeGetSearch]) {
      const rId = safeEl.getAttribute("data-nexus-ref");
      if (!trigOut[rId] || trigOut[rId].search_triggered !== true) {
        throw new Error(`Test 28d expected safe search trigger on ${rId}: ${JSON.stringify(trigOut[rId])}`);
      }
      if (!safeEl._dispatchedEvents.includes("keydown") || !safeEl._dispatchedEvents.includes("keyup")) {
        throw new Error(`Test 28d missing Enter key events on ${rId}: ${JSON.stringify(safeEl._dispatchedEvents)}`);
      }
    }
    if (!spaSearchInput._dispatchedEvents.includes("search")) {
      throw new Error("Test 28d type='search' input should dispatch 'search' event");
    }

    for (const badEl of [postSearch, noMethodSearch, nonSearchInput, mutatingCtxSearch, mutatingHandlerSearch, sensGetSearch]) {
      const rId = badEl.getAttribute("data-nexus-ref");
      if (trigOut[rId].search_triggered !== false || trigOut[rId].trigger_status !== "blocked") {
        throw new Error(`Test 28d MUST block search trigger on unsafe input ${rId}: ${JSON.stringify(trigOut[rId])}`);
      }
      if (badEl._dispatchedEvents.includes("keydown")) {
        throw new Error(`Test 28d MUST NOT dispatch keydown on unsafe input ${rId}`);
      }
    }
    if (searchTextarea._dispatchedEvents.includes("keydown")) {
      throw new Error("Test 28d textarea MUST NOT dispatch Enter keydown");
    }

    // Check serialized execution of fillFormFieldsInFrame with options in isolated VM context
    spaSearchInput._dispatchedEvents = [];
    const fillCtx = vm.createContext({
      document: global.document,
      window: global.window,
      Node: global.Node,
      Event: global.Event,
      console,
    });
    const serFillRes = vm.runInContext(
      `(${evalFillFunc.toString()})(${JSON.stringify({ [spaSearchInput.getAttribute("data-nexus-ref")]: "roof" })}, { submit_search: true })`,
      fillCtx
    );
    if (!serFillRes[spaSearchInput.getAttribute("data-nexus-ref")].search_triggered) {
      throw new Error(`Test 28d isolated VM serialization failed for fillFormFieldsInFrame submit_search: ${JSON.stringify(serFillRes)}`);
    }

    // Verify background.js handleReadTabs SW PDF fetch fallback when save_media=true
    const swPdfBytes = Buffer.from("%PDF-1.4\n" + "B".repeat(200));
    const swFetchCalls = [];
    const swPdfContext = {
      console,
      URL,
      Set,
      Map,
      Date,
      Math,
      JSON,
      Promise,
      Uint8Array,
      btoa,
      atob,
      setTimeout,
      clearTimeout,
      fetch: async (url, opts) => {
        swFetchCalls.push({ url: String(url), opts });
        return {
          ok: true,
          status: 200,
          headers: { get: (k) => (String(k).toLowerCase() === "content-type" ? "application/pdf" : null) },
          arrayBuffer: async () => swPdfBytes.buffer.slice(swPdfBytes.byteOffset, swPdfBytes.byteOffset + swPdfBytes.byteLength),
        };
      },
      navigator: { userAgent: "TestAgent" },
      WebSocket: { OPEN: 1, CONNECTING: 0 },
      importScripts: () => {},
      chrome: {
        tabs: {
          query: async () => [{ id: 901, windowId: 1, index: 0, title: "Notice.pdf", url: "https://www.buildinglink.com/docs/notice.pdf", active: true, pinned: false, status: "complete", groupId: -1 }],
          get: async () => ({ id: 901, title: "Notice.pdf", url: "https://www.buildinglink.com/docs/notice.pdf", status: "complete" }),
        },
        tabGroups: { query: async () => [] },
        scripting: {
          executeScript: async ({ func }) => {
            if (func.name === "extractTabMarkdownReadOnly") {
              return [{
                frameId: 0,
                result: {
                  title: "Notice.pdf",
                  url: "https://www.buildinglink.com/docs/notice.pdf",
                  markdown: "## Embedded Documents & Viewers\n- **DOCUMENT** `application/pdf`",
                  char_count: 60,
                  truncated: false,
                  is_subframe: false,
                  has_form_controls: false,
                  media_count: 0,
                  embedded_documents: [{
                    kind: "document",
                    url: "https://www.buildinglink.com/docs/notice.pdf",
                    mime_type: "application/pdf",
                    title: "Notice.pdf",
                    media_id: null,
                    is_pdf_like: true,
                  }],
                },
              }];
            }
            return [];
          },
        },
        storage: { local: { get: async () => ({ nexus_profile_id: "test-prof-id", nexus_profile_label: "Bill" }), set: async () => {} } },
      },
    };
    vm.createContext(swPdfContext);
    vm.runInContext(fs.readFileSync(domExtractorPath, "utf8"), swPdfContext);
    vm.runInContext(fs.readFileSync(tabActionsPath, "utf8"), swPdfContext);
    vm.runInContext(fs.readFileSync(formFillerPath, "utf8"), swPdfContext);
    vm.runInContext(fs.readFileSync(bgPath, "utf8"), swPdfContext);
    const swReadOut = await swPdfContext.handleReadTabs({ tab_ids: [901], save_media: true });
    const swTab = swReadOut.tabs && swReadOut.tabs[0];
    if (!swTab || !swTab.media_items || swTab.media_items.length !== 1 || swTab.media_items[0].mime_type !== "application/pdf" || swTab.media_items[0].kind !== "document") {
      throw new Error(`Test 28c SW PDF fallback failed: ${JSON.stringify(swTab)}`);
    }
    if (!swFetchCalls.some((c) => c.url.includes("notice.pdf") && c.opts && c.opts.credentials === "include")) {
      throw new Error(`Test 28c SW PDF fallback did not fetch with credentials='include': ${JSON.stringify(swFetchCalls)}`);
    }

    // ── Test 29: v1.7.1 Rich contenteditable Editing Pipeline & Focus-Transfer SPA Clicks ──
    const origDoc29 = global.document;
    const origGetSelection29 = global.window.getSelection;
    const restoreGlobals29 = () => {
      global.document = origDoc29;
      if (origGetSelection29 === undefined) delete global.window.getSelection;
      else global.window.getSelection = origGetSelection29;
    };
    try {
      // Build an isolated MockDocument so `querySelectorAllDeep` sees Test 29 nodes cleanly
      const ceRoot29 = new MockNode("html");
      const ceBody29 = ceRoot29.appendChild(new MockNode("body"));
      global.document = attachDocumentHelpers(ceRoot29, "Google Messages", ceBody29);

      const ceBox29 = ceBody29.appendChild(
        new MockNode("div", {
          contenteditable: "true",
          "aria-label": "Type an RCS message to Ari Zizzo",
          "data-nexus-ref": "f0_ce1",
        })
      );
      const cePlain29 = ceBody29.appendChild(
        new MockNode("div", {
          contenteditable: "plaintext-only",
          "aria-label": "Plaintext compose",
          "data-nexus-ref": "f0_ce2",
        })
      );
      const navLink29 = ceBody29.appendChild(
        new MockNode("a", { href: "/web/conversations/EgMxMTM", "data-nexus-ref": "f0_nav1" }, "Rob & Juan")
      );
      const optItem29 = ceBody29.appendChild(
        new MockNode("div", { role: "option", "data-nexus-ref": "f0_opt1" }, "Suggestion")
      );

      // Track focus, blur, click order, and dispatched events
      const ceEvents29 = [];
      let ceFocused29 = 0;
      let ceBlurred29 = 0;
      let rangeSelectedNode29 = null;
      let execCalls29 = [];
      let orderLog29 = [];

      ceBox29.focus = () => {
        ceFocused29 += 1;
      };
      ceBox29.blur = () => {
        ceBlurred29 += 1;
        orderLog29.push("blur");
      };
      const origCeDispatch29 = ceBox29.dispatchEvent.bind(ceBox29);
      ceBox29.dispatchEvent = (evt) => {
        ceEvents29.push(evt);
        return origCeDispatch29(evt);
      };
      let plainFocused29 = 0;
      const plainEvents29 = [];
      cePlain29.focus = () => {
        plainFocused29 += 1;
      };
      const origPlainDispatch29 = cePlain29.dispatchEvent.bind(cePlain29);
      cePlain29.dispatchEvent = (evt) => {
        plainEvents29.push(evt);
        return origPlainDispatch29(evt);
      };

      global.document.createRange = () => ({
        selectNodeContents: (node) => {
          rangeSelectedNode29 = node;
        },
      });
      global.window.getSelection = () => ({
        removeAllRanges: () => {},
        addRange: () => {},
      });
      global.document.execCommand = (cmd, _ui, val) => {
        execCalls29.push({ cmd, val });
        if (cmd === "insertText") {
          ceBox29.textContent = String(val);
          return true;
        }
        if (cmd === "delete") {
          ceBox29.textContent = "";
          return true;
        }
        return false;
      };

      // 29a. Native execCommand insertText + clear (delete) with InputEvent/keyup/change and zero keydown/Enter
      const execFill29 = evalFillFunc({ f0_ce1: "Yo safe flight tomorrow" });
      const execInput29 = ceEvents29.find((e) => e.type === "input");
      const execKeyup29 = ceEvents29.find((e) => e.type === "keyup");
      const execFocusin29 = ceEvents29.find((e) => e.type === "focusin");
      if (
        execFill29.f0_ce1.status !== "filled" ||
        execFill29.f0_ce1.fill_method !== "execCommand" ||
        ceBox29.textContent !== "Yo safe flight tomorrow" ||
        ceFocused29 !== 1 ||
        rangeSelectedNode29 !== ceBox29 ||
        execCalls29.length !== 1 ||
        execCalls29[0].cmd !== "insertText" ||
        execCalls29[0].val !== "Yo safe flight tomorrow" ||
        !execFocusin29 || execFocusin29.composed !== true ||
        !execInput29 || execInput29.inputType !== "insertText" || execInput29.data !== "Yo safe flight tomorrow" || execInput29.composed !== true ||
        !execKeyup29 || execKeyup29.key !== "Unidentified" || execKeyup29.composed !== true ||
        !ceEvents29.some((e) => e.type === "change" && e.composed === true) ||
        ceEvents29.some((e) => e.type === "keydown")
      ) {
        throw new Error(`Test 29a execCommand insertText failed: ${JSON.stringify({ out: execFill29, execCalls29, ceFocused29, events: ceEvents29.map((e) => ({ type: e.type, inputType: e.inputType, data: e.data, key: e.key, composed: e.composed })) })}`);
      }

      execCalls29 = [];
      ceEvents29.length = 0;
      const execClear29 = evalFillFunc({ f0_ce1: "" });
      const clearInput29 = ceEvents29.find((e) => e.type === "input");
      if (
        execClear29.f0_ce1.fill_method !== "execCommand" ||
        ceBox29.textContent !== "" ||
        execCalls29.length !== 1 ||
        execCalls29[0].cmd !== "delete" ||
        !clearInput29 || clearInput29.inputType !== "deleteContentBackward" || clearInput29.data !== null ||
        ceEvents29.some((e) => e.type === "keydown")
      ) {
        throw new Error(`Test 29a execCommand delete failed: ${JSON.stringify({ out: execClear29, execCalls29, tc: ceBox29.textContent, events: ceEvents29.map((e) => ({ type: e.type, inputType: e.inputType, data: e.data })) })}`);
      }

      // 29b. Fallback beforeinput -> mutate -> input -> keyup -> change when execCommand is unavailable
      delete global.document.execCommand;
      const fbFill29 = evalFillFunc({ f0_ce2: "Fallback draft" });
      const beforeEvt29 = plainEvents29.find((e) => e.type === "beforeinput");
      const inputEvt29 = plainEvents29.find((e) => e.type === "input");
      const keyupEvt29 = plainEvents29.find((e) => e.type === "keyup");
      const changeEvt29 = plainEvents29.find((e) => e.type === "change");
      if (
        fbFill29.f0_ce2.status !== "filled" ||
        fbFill29.f0_ce2.fill_method !== "input_event_fallback" ||
        cePlain29.textContent !== "Fallback draft" ||
        plainFocused29 !== 1 ||
        !beforeEvt29 || beforeEvt29.inputType !== "insertText" || beforeEvt29.data !== "Fallback draft" || beforeEvt29.composed !== true ||
        !inputEvt29 || inputEvt29.inputType !== "insertText" || inputEvt29.data !== "Fallback draft" || inputEvt29.composed !== true ||
        !keyupEvt29 || keyupEvt29.key !== "Unidentified" || keyupEvt29.composed !== true ||
        !changeEvt29 || changeEvt29.composed !== true
      ) {
        throw new Error(`Test 29b InputEvent fallback failed: ${JSON.stringify({ out: fbFill29, plainFocused29, events: plainEvents29.map((e) => ({ type: e.type, inputType: e.inputType, data: e.data, key: e.key, composed: e.composed })) })}`);
      }

      // 29c. Focus-transfer blur before SPA link click; skipped for role="option"
      navLink29.click = () => {
        orderLog29.push("click_nav");
      };
      optItem29.click = () => {
        orderLog29.push("click_opt");
      };
      Object.defineProperty(global.document, "activeElement", {
        value: ceBox29,
        configurable: true,
      });
      evalClick("f0_nav1");
      if (ceBlurred29 !== 1 || orderLog29.join(",") !== "blur,click_nav") {
        throw new Error(`Test 29c SPA click did not blur active contenteditable before click: ${JSON.stringify({ ceBlurred29, orderLog29 })}`);
      }
      ceBlurred29 = 0;
      orderLog29 = [];
      evalClick("f0_opt1");
      if (ceBlurred29 !== 0 || orderLog29.join(",") !== "click_opt") {
        throw new Error(`Test 29c role=option click must NOT blur active contenteditable: ${JSON.stringify({ ceBlurred29, orderLog29 })}`);
      }

      // 29d. Isolated VM serialization check for fillFormFieldsInFrame contenteditable path
      const ceVmBox29 = new MockNode("div", { contenteditable: "true", "data-nexus-ref": "f0_vm_ce" });
      ceVmBox29.focus = () => {};
      const ceVmBody29 = new MockNode("body");
      ceVmBody29.appendChild(ceVmBox29);
      const ceVmCtx29 = vm.createContext({
        document: {
          body: ceVmBody29,
          documentElement: ceVmBody29,
          querySelectorAll: (sel) => ceVmBody29.querySelectorAll(sel),
        },
        window: {},
        Node: global.Node,
        Event: global.Event,
        console,
      });
      const ceVmRes29 = vm.runInContext(
        `(${evalFillFunc.toString()})({ f0_vm_ce: "VM draft ok" })`,
        ceVmCtx29
      );
      if (ceVmRes29.f0_vm_ce.status !== "filled" || ceVmRes29.f0_vm_ce.fill_method !== "input_event_fallback" || ceVmBox29.textContent !== "VM draft ok") {
        throw new Error(`Test 29d isolated VM serialization failed: ${JSON.stringify(ceVmRes29)}`);
      }
    } finally {
      restoreGlobals29();
    }

    // ── Test 30: v1.7.3 display: contents Rescue, ARIA Grid/Row GFM Tables, Sidebar Cap & VM Isolation ──
    {
      // 30a. display: contents wrapper stays traversable even when checkVisibility() returns false;
      // display: none, aria-hidden="true", and display: block + checkVisibility() === false remain pruned.
      const dcRoot = new MockNode("html");
      const dcBody = dcRoot.appendChild(new MockNode("body"));
      const dcMain = dcBody.appendChild(new MockNode("main"));
      dcMain.appendChild(new MockNode("h1", {}, "Contacts Directory"));
      const cWizContents = dcMain.appendChild(
        new MockNode("c-wiz", {
          style: { display: "contents" },
          checkVisibility: () => false,
        })
      );
      cWizContents.appendChild(new MockNode("p", {}, "Visible child inside display contents wrapper."));
      const cWizNone = dcMain.appendChild(
        new MockNode("div", {
          style: { display: "none" },
          checkVisibility: () => false,
        })
      );
      cWizNone.appendChild(new MockNode("p", {}, "SHOULD_NOT_APPEAR_DISPLAY_NONE"));
      const cWizAriaHidden = dcMain.appendChild(
        new MockNode("div", {
          "aria-hidden": "true",
          style: { display: "contents" },
        })
      );
      cWizAriaHidden.appendChild(new MockNode("p", {}, "SHOULD_NOT_APPEAR_ARIA_HIDDEN"));
      const blockHidden = dcMain.appendChild(
        new MockNode("div", {
          style: { display: "block" },
          checkVisibility: () => false,
        })
      );
      blockHidden.appendChild(new MockNode("p", {}, "SHOULD_NOT_APPEAR_BLOCK_HIDDEN"));

      // 30b. ARIA role="grid" with display: contents rowgroup -> GFM table + textFilter header preservation
      const ariaGrid = dcMain.appendChild(new MockNode("div", { role: "grid" }));
      const gridWrapper = ariaGrid.appendChild(
        new MockNode("c-wiz", {
          style: { display: "contents" },
          checkVisibility: () => false,
        })
      );
      const hdrRow = gridWrapper.appendChild(new MockNode("div", { role: "row" }));
      hdrRow.appendChild(new MockNode("div", { role: "columnheader" }, "Name"));
      hdrRow.appendChild(new MockNode("div", { role: "columnheader" }, "Email"));
      hdrRow.appendChild(new MockNode("div", { role: "columnheader" }, "Phone"));

      const dataRow1 = gridWrapper.appendChild(new MockNode("div", { role: "row" }));
      dataRow1.appendChild(new MockNode("div", { role: "gridcell" }, "Alice Gavin"));
      dataRow1.appendChild(new MockNode("div", { role: "gridcell" }, "alice@example.com"));
      dataRow1.appendChild(new MockNode("div", { role: "gridcell" }, "646-645-7832"));

      const dataRow2 = gridWrapper.appendChild(new MockNode("div", { role: "row" }));
      dataRow2.appendChild(new MockNode("div", { role: "gridcell" }, "Tamiko Fung"));
      dataRow2.appendChild(new MockNode("div", { role: "gridcell" }, "tamiko@example.com"));
      dataRow2.appendChild(new MockNode("div", { role: "gridcell" }, "917-941-3634"));

      // 30c. Standalone role="row" rendered outside an enclosing role="grid"/role="table"
      const listHost = dcMain.appendChild(new MockNode("div", { role: "list" }));
      const looseRow = listHost.appendChild(new MockNode("div", { role: "row" }));
      looseRow.appendChild(new MockNode("div", { role: "gridcell" }, "Susan Jantzen"));
      looseRow.appendChild(new MockNode("div", { role: "gridcell" }, "susan@example.com"));
      looseRow.appendChild(new MockNode("div", { role: "gridcell" }, "917-544-8306"));

      // Ensure body text comfortably exceeds PRIORITY_SELECTORS threshold
      dcMain.appendChild(
        new MockNode(
          "p",
          {},
          "Additional directory footer metadata describing synchronized Google Contacts labels, frequent contacts, and export controls for testing."
        )
      );

      global.document = attachDocumentHelpers(dcRoot, "Google Contacts", dcBody);
      global.window.location.href = "https://contacts.google.com/";
      const dcOut = evalFunc(35000, false, null, null);
      if (
        !dcOut.markdown.includes("Visible child inside display contents wrapper.") ||
        dcOut.markdown.includes("SHOULD_NOT_APPEAR_DISPLAY_NONE") ||
        dcOut.markdown.includes("SHOULD_NOT_APPEAR_ARIA_HIDDEN") ||
        dcOut.markdown.includes("SHOULD_NOT_APPEAR_BLOCK_HIDDEN")
      ) {
        throw new Error(`Test 30a display: contents visibility failed: ${dcOut.markdown}`);
      }
      if (
        !dcOut.markdown.includes("| Name | Email | Phone |") ||
        !dcOut.markdown.includes("| --- | --- | --- |") ||
        !dcOut.markdown.includes("| Alice Gavin | alice@example.com | 646-645-7832 |") ||
        !dcOut.markdown.includes("| Tamiko Fung | tamiko@example.com | 917-941-3634 |")
      ) {
        throw new Error(`Test 30b ARIA grid GFM table failed: ${dcOut.markdown}`);
      }
      if (!dcOut.markdown.includes("| Susan Jantzen | susan@example.com | 917-544-8306 |")) {
        throw new Error(`Test 30c standalone ARIA role=row failed: ${dcOut.markdown}`);
      }
      const dcFiltered = evalFunc(35000, false, null, "Tamiko");
      if (
        !dcFiltered.markdown.includes("| Name | Email | Phone |") ||
        !dcFiltered.markdown.includes("| Tamiko Fung | tamiko@example.com | 917-941-3634 |") ||
        dcFiltered.markdown.includes("Alice Gavin")
      ) {
        throw new Error(`Test 30b textFilter GFM header preservation failed: ${dcFiltered.markdown}`);
      }

      // 30d. Google Messages sidebar cap lifted from 50 -> 200 with overflow count label
      const makeMessagesSidebar = (count) => {
        const mRoot = new MockNode("html");
        const mBody = mRoot.appendChild(new MockNode("body"));
        const mNav = mBody.appendChild(new MockNode("mws-conversations-list"));
        for (let i = 1; i <= count; i += 1) {
          const item = mNav.appendChild(new MockNode("mws-conversation-list-item"));
          const link = item.appendChild(
            new MockNode("a", { href: `https://messages.google.com/web/conversations/conv_${i}` })
          );
          link.appendChild(new MockNode("span", { "data-e2e-conversation-name": "" }, `Contact ${i}`));
          link.appendChild(new MockNode("span", { "data-e2e-conversation-snippet": "" }, `Msg ${i}`));
        }
        return { mRoot, mBody };
      };
      global.window.location.href = "https://messages.google.com/web/conversations";
      const sb65 = makeMessagesSidebar(65);
      global.document = attachDocumentHelpers(sb65.mRoot, "Google Messages", sb65.mBody);
      const out65 = evalFunc(35000, false, null, null);
      if (
        !out65.markdown.includes("## Inbox Conversations (65 visible)") ||
        !out65.markdown.includes("Contact 65")
      ) {
        throw new Error(`Test 30d 65-item sidebar failed: ${out65.markdown.slice(0, 400)}`);
      }
      const sb205 = makeMessagesSidebar(205);
      global.document = attachDocumentHelpers(sb205.mRoot, "Google Messages", sb205.mBody);
      const out205 = evalFunc(35000, false, null, null);
      const sidebar205 = out205.markdown.split("\n\n---\n\n")[0] || "";
      if (
        !sidebar205.includes("## Inbox Conversations (200 of 205 visible; capped at 200)") ||
        !sidebar205.includes("Contact 200") ||
        sidebar205.includes("Contact 201")
      ) {
        throw new Error(`Test 30d 205-item sidebar cap failed: ${sidebar205.slice(0, 400)} ... ${sidebar205.slice(-200)}`);
      }

      // 30e. Isolated VM serialization check for extractTabMarkdownReadOnly with new v1.7.3 helpers
      const vmDocBody30 = new MockNode("body");
      const vmGrid30 = vmDocBody30.appendChild(new MockNode("div", { role: "grid" }));
      const vmRowH30 = vmGrid30.appendChild(new MockNode("div", { role: "row" }));
      vmRowH30.appendChild(new MockNode("div", { role: "columnheader" }, "Col A"));
      vmRowH30.appendChild(new MockNode("div", { role: "columnheader" }, "Col B"));
      const vmRowD30 = vmGrid30.appendChild(new MockNode("div", { role: "row" }));
      vmRowD30.appendChild(new MockNode("div", { role: "gridcell" }, "Val 1"));
      vmRowD30.appendChild(new MockNode("div", { role: "gridcell" }, "Val 2"));
      vmDocBody30.appendChild(
        new MockNode(
          "p",
          {},
          "Surrounding directory context ensuring the extracted markdown exceeds the sparse-DOM innerText fallback threshold during isolated VM serialization verification."
        )
      );
      const vmCtx30 = vm.createContext({
        document: {
          title: "VM Grid Test",
          body: vmDocBody30,
          documentElement: vmDocBody30,
          contentType: "text/html",
          querySelector: (sel) => vmDocBody30.querySelector(sel),
          querySelectorAll: (sel) => vmDocBody30.querySelectorAll(sel),
        },
        window: {
          self: {},
          top: {},
          location: { href: "https://contacts.google.com/" },
          getComputedStyle: (el) => (el && el.style ? el.style : {}),
        },
        Node: global.Node,
        URL,
        console,
      });
      vmCtx30.window.self = vmCtx30.window;
      vmCtx30.window.top = vmCtx30.window;
      const vmOut30 = vm.runInContext(`(${evalFunc.toString()})(35000, false, null, null)`, vmCtx30);
      if (!vmOut30.markdown.includes("| Col A | Col B |") || !vmOut30.markdown.includes("| Val 1 | Val 2 |")) {
        throw new Error(`Test 30e isolated VM ARIA grid failed: ${JSON.stringify(vmOut30.markdown)}`);
      }
    }

    // ── Test 31: v1.7.4 SPA Hydration Detection, Settle Retry & Per-Window Focus-and-Restore ──
    {
      // Helper creating a minimal fake-document sandbox for direct `checkSpaDomReadyInFrame` checks
      const runReadyProbeInVm = ({ href, readyState = "complete", bodyNode, innerTextOverride = null }) => {
        if (innerTextOverride !== null) {
          bodyNode.innerText = innerTextOverride;
        }
        const docShim = {
          readyState,
          body: bodyNode,
          querySelector: (sel) => bodyNode.querySelector(sel) || (bodyNode.matches(sel) ? bodyNode : null),
          querySelectorAll: (sel) => {
            const matches = [];
            if (bodyNode.matches(sel)) matches.push(bodyNode);
            for (const el of bodyNode.querySelectorAll(sel)) {
              if (!matches.includes(el)) matches.push(el);
            }
            return matches;
          },
        };
        const ctx = vm.createContext({
          document: docShim,
          window: {
            location: { href },
            getComputedStyle: (el) => ({ display: "block", visibility: "visible", ...(el && el.style ? el.style : {}) }),
          },
          console,
        });
        return vm.runInContext(`(${checkSpaDomReadyInFrame.toString()})()`, ctx);
      };

      // 31a. HiringCafe, Ashby /application, [aria-busy="true"], generic loading shells & false-positive guards
      const hcLoadingText = ("HiringCafe Saved Search Filters " + "Remote AI Engineer ".repeat(13) + "Loading your feed...").slice(0, 303);
      const hcLoadingBody = new MockNode("body");
      hcLoadingBody.appendChild(new MockNode("p", {}, hcLoadingText));
      const hcResLoading = runReadyProbeInVm({ href: "https://hiringcafe.com/saved?feed=abc", bodyNode: hcLoadingBody });
      if (hcResLoading.ready !== false || hcResLoading.reason !== "hiringcafe_hydrating") {
        throw new Error(`Test 31a HiringCafe ASCII loading shell failed: ${JSON.stringify(hcResLoading)}`);
      }

      const hcEllipsisBody = new MockNode("body");
      hcEllipsisBody.appendChild(new MockNode("p", {}, "HiringCafe — Loading your feed…"));
      const hcResEllipsis = runReadyProbeInVm({ href: "https://hiring.cafe/saved?feed=abc", bodyNode: hcEllipsisBody });
      if (hcResEllipsis.ready !== false || hcResEllipsis.reason !== "hiringcafe_hydrating") {
        throw new Error(`Test 31a HiringCafe Unicode ellipsis failed: ${JSON.stringify(hcResEllipsis)}`);
      }

      const hcSparseNavBody = new MockNode("body");
      hcSparseNavBody.appendChild(new MockNode("header", {}, "HiringCafe Saved Searches Profile Settings"));
      const hcResSparse = runReadyProbeInVm({ href: "https://hiringcafe.com/saved?feed=abc", bodyNode: hcSparseNavBody });
      if (hcResSparse.ready !== false || hcResSparse.reason !== "hiringcafe_hydrating") {
        throw new Error(`Test 31a HiringCafe sparse nav shell failed: ${JSON.stringify(hcResSparse)}`);
      }

      const hcBusyBody = new MockNode("body");
      hcBusyBody.appendChild(new MockNode("div", { "aria-busy": "true" }, "Skeleton cards"));
      const hcResBusy = runReadyProbeInVm({ href: "https://hiringcafe.com/saved?feed=abc", bodyNode: hcBusyBody });
      if (hcResBusy.ready !== false || hcResBusy.reason !== "hiringcafe_aria_busy") {
        throw new Error(`Test 31a HiringCafe aria-busy failed: ${JSON.stringify(hcResBusy)}`);
      }

      const hcHydratedBody = new MockNode("body");
      hcHydratedBody.appendChild(new MockNode("a", { href: "https://hiringcafe.com/viewjob/123" }, "AI Engineer — Acme"));
      const hcResReady = runReadyProbeInVm({ href: "https://hiringcafe.com/saved?feed=abc", bodyNode: hcHydratedBody });
      if (hcResReady.ready !== true || hcResReady.reason !== "hiringcafe_hydrated") {
        throw new Error(`Test 31a HiringCafe hydrated feed failed: ${JSON.stringify(hcResReady)}`);
      }

      const hcEmptyBody = new MockNode("body");
      hcEmptyBody.appendChild(new MockNode("p", {}, "No saved jobs yet. Browse roles to save them."));
      const hcResEmpty = runReadyProbeInVm({ href: "https://hiringcafe.com/saved?feed=abc", bodyNode: hcEmptyBody });
      if (hcResEmpty.ready !== true || hcResEmpty.reason !== "hiringcafe_hydrated") {
        throw new Error(`Test 31a HiringCafe empty-state failed: ${JSON.stringify(hcResEmpty)}`);
      }

      const ashbyLoadingBody = new MockNode("body");
      ashbyLoadingBody.appendChild(new MockNode("p", {}, "Acme Corp — Senior AI Engineer Fetching application form"));
      const ashbyResLoading = runReadyProbeInVm({ href: "https://jobs.ashbyhq.com/acme/1234/application", bodyNode: ashbyLoadingBody });
      if (ashbyResLoading.ready !== false || ashbyResLoading.reason !== "ashby_hydrating") {
        throw new Error(`Test 31a Ashby loading shell failed: ${JSON.stringify(ashbyResLoading)}`);
      }

      const ashbyReadyBody = new MockNode("body");
      const ashbyForm = ashbyReadyBody.appendChild(new MockNode("form"));
      ashbyForm.appendChild(new MockNode("input", { type: "text", name: "name" }));
      const ashbyResReady = runReadyProbeInVm({ href: "https://jobs.ashbyhq.com/acme/1234/application", bodyNode: ashbyReadyBody });
      if (ashbyResReady.ready !== true || ashbyResReady.reason !== "ashby_hydrated") {
        throw new Error(`Test 31a Ashby hydrated form failed: ${JSON.stringify(ashbyResReady)}`);
      }

      const ashbyClosedBody = new MockNode("body");
      ashbyClosedBody.appendChild(new MockNode("p", {}, "This job is no longer accepting applications."));
      const ashbyResClosed = runReadyProbeInVm({ href: "https://jobs.ashbyhq.com/acme/1234/application", bodyNode: ashbyClosedBody });
      if (ashbyResClosed.ready !== true || ashbyResClosed.reason !== "ashby_hydrated") {
        throw new Error(`Test 31a Ashby closed notice failed: ${JSON.stringify(ashbyResClosed)}`);
      }

      const genBusyBody = new MockNode("body");
      genBusyBody.appendChild(new MockNode("div", { "aria-busy": "true" }, "Loading items"));
      const genResBusy = runReadyProbeInVm({ href: "https://app.example.com/list", bodyNode: genBusyBody });
      if (genResBusy.ready !== false || genResBusy.reason !== "spa_aria_busy") {
        throw new Error(`Test 31a generic aria-busy failed: ${JSON.stringify(genResBusy)}`);
      }

      const genHiddenBusyBody = new MockNode("body");
      genHiddenBusyBody.appendChild(new MockNode("div", { "aria-busy": "true", style: { display: "none" } }, "Spinner"));
      genHiddenBusyBody.appendChild(new MockNode("p", {}, "Rendered dashboard content ready for reading."));
      const genResHiddenBusy = runReadyProbeInVm({ href: "https://app.example.com/list", bodyNode: genHiddenBusyBody });
      if (genResHiddenBusy.ready !== true) {
        throw new Error(`Test 31a hidden aria-busy should not stall: ${JSON.stringify(genResHiddenBusy)}`);
      }

      const genLongArticleBody = new MockNode("body");
      genLongArticleBody.appendChild(new MockNode("p", {}, "A tutorial explaining loading your feed states in React. ".repeat(40)));
      genLongArticleBody.appendChild(new MockNode("span", { "aria-busy": "true" }, "●"));
      const genResLong = runReadyProbeInVm({ href: "https://blog.example.com/react-loading", bodyNode: genLongArticleBody });
      if (genResLong.ready !== true) {
        throw new Error(`Test 31a long hydrated article falsely stalled: ${JSON.stringify(genResLong)}`);
      }

      const genLongMainBusyBody = new MockNode("body");
      genLongMainBusyBody.appendChild(new MockNode("main", { "aria-busy": "true" }, "Skeleton row content ".repeat(100)));
      const genResMainBusy = runReadyProbeInVm({ href: "https://app.example.com/skeleton", bodyNode: genLongMainBusyBody });
      if (genResMainBusy.ready !== false || genResMainBusy.reason !== "spa_aria_busy") {
        throw new Error(`Test 31a root <main aria-busy="true"> failed: ${JSON.stringify(genResMainBusy)}`);
      }

      const genShortLoadingBody = new MockNode("body");
      genShortLoadingBody.appendChild(new MockNode("p", {}, "Loading..."));
      const genResShort = runReadyProbeInVm({ href: "https://app.example.com/boot", bodyNode: genShortLoadingBody });
      if (genResShort.ready !== false || genResShort.reason !== "spa_loading_placeholder") {
        throw new Error(`Test 31a short generic loading shell failed: ${JSON.stringify(genResShort)}`);
      }

      const genTinyOkBody = new MockNode("body");
      genTinyOkBody.appendChild(new MockNode("p", {}, "OK"));
      const genResOk = runReadyProbeInVm({ href: "https://health.example.com/ping", bodyNode: genTinyOkBody });
      if (genResOk.ready !== true || genResOk.reason !== "dom_ready") {
        throw new Error(`Test 31a tiny complete page falsely stalled: ${JSON.stringify(genResOk)}`);
      }

      const msgWaitBody = new MockNode("body");
      msgWaitBody.appendChild(new MockNode("p", {}, "Messages loading"));
      const msgResWait = runReadyProbeInVm({ href: "https://messages.google.com/web/conversations", bodyNode: msgWaitBody });
      if (msgResWait.ready !== false || msgResWait.reason !== "messages_hydrating") {
        throw new Error(`Test 31a Google Messages hydrating regression: ${JSON.stringify(msgResWait)}`);
      }

      // Helper building an isolated MV3 service-worker VM with fake monotonic clock for fast hydration tests
      const createHydrationSwEnv = ({ tabsState, onProbe, onExtract, throwOnGetPrior = false }) => {
        let fakeNow = 100000;
        const updateLog = [];
        const probeCounts = new Map();
        const extractCounts = new Map();
        const priorCloseThrown = new Set();

        const fakeDate = class extends Date {
          static now() { return fakeNow; }
        };
        const fakeSetTimeout = (fn, ms) => {
          fakeNow += Math.max(1, Number(ms) || 1);
          return setImmediate(fn);
        };

        const ctx = {
          console,
          URL,
          Set,
          Map,
          Date: fakeDate,
          Math,
          JSON,
          Promise,
          Number,
          Array,
          Object,
          String,
          Boolean,
          RegExp,
          Error,
          setTimeout: fakeSetTimeout,
          clearTimeout: () => {},
          navigator: { userAgent: "TestAgent" },
          WebSocket: { OPEN: 1, CONNECTING: 0 },
          importScripts: () => {},
          chrome: {
            tabs: {
              query: async (q = {}) => {
                return tabsState.filter((t) => {
                  if (q.windowId !== undefined && t.windowId !== q.windowId) return false;
                  if (q.active !== undefined && Boolean(t.active) !== Boolean(q.active)) return false;
                  return true;
                }).map((t) => ({ ...t }));
              },
              get: async (id) => {
                if (throwOnGetPrior && priorCloseThrown.has(id)) {
                  throw new Error("Tab closed mid-hydration");
                }
                const found = tabsState.find((t) => t.id === id);
                if (!found) throw new Error(`Tab ${id} not found`);
                return { ...found };
              },
              update: async (id, patch = {}) => {
                updateLog.push({ id, patch: { ...patch } });
                const target = tabsState.find((t) => t.id === id);
                if (!target) throw new Error(`Tab ${id} not found`);
                if (patch.active === true) {
                  for (const t of tabsState) {
                    if (t.windowId === target.windowId) {
                      t.active = t.id === id;
                    }
                  }
                  if (throwOnGetPrior && id !== 999) {
                    // Mark prior tab 50 closed after target tab is activated
                    priorCloseThrown.add(50);
                  }
                }
                return { ...target };
              },
            },
            tabGroups: { query: async () => [] },
            scripting: {
              executeScript: async ({ target, func }) => {
                const tid = target.tabId;
                const tab = tabsState.find((t) => t.id === tid);
                if (func.name === "checkSpaDomReadyInFrame") {
                  const n = (probeCounts.get(tid) || 0) + 1;
                  probeCounts.set(tid, n);
                  return [{ frameId: 0, result: onProbe(tab, n) }];
                }
                if (func.name === "extractTabMarkdownReadOnly") {
                  const n = (extractCounts.get(tid) || 0) + 1;
                  extractCounts.set(tid, n);
                  return [{ frameId: 0, result: onExtract(tab, n) }];
                }
                return [];
              },
            },
            storage: { local: { get: async () => ({ nexus_profile_id: "test-prof", nexus_profile_label: "Bill" }), set: async () => {} } },
          },
        };
        vm.createContext(ctx);
        vm.runInContext(fs.readFileSync(domExtractorPath, "utf8"), ctx);
        vm.runInContext(fs.readFileSync(tabActionsPath, "utf8"), ctx);
        vm.runInContext(fs.readFileSync(formFillerPath, "utf8"), ctx);
        vm.runInContext(fs.readFileSync(bgPath, "utf8"), ctx);
        return { ctx, updateLog, probeCounts, extractCounts };
      };

      // 31b. Unfocused HiringCafe tab ("complete", stalled at 303 chars) triggers focus-and-restore -> hydrates cleanly
      {
        const tabs = [
          { id: 50, windowId: 1, index: 0, title: "Inbox", url: "https://mail.example.com", active: true, pinned: true, status: "complete", groupId: -1 },
          { id: 201, windowId: 1, index: 1, title: "HiringCafe", url: "https://hiringcafe.com/saved?feed=abc", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const env = createHydrationSwEnv({
          tabsState: tabs,
          onProbe: (tab) => (tab.active ? { ready: true, reason: "hiringcafe_hydrated" } : { ready: false, reason: "hiringcafe_hydrating" }),
          onExtract: (tab) => (tab.active || env.extractCounts.get(tab.id) > 1
            ? { title: "HiringCafe", url: tab.url, markdown: "# Saved Jobs\n- [AI Engineer — Acme](https://hiringcafe.com/viewjob/123)", char_count: 800, truncated: false, is_subframe: false }
            : { title: "HiringCafe", url: tab.url, markdown: hcLoadingText, char_count: 303, truncated: false, is_subframe: false }),
        });
        const out = await env.ctx.handleReadTabs({ tab_ids: [201] });
        const t = out.tabs[0];
        if (
          !t.ok ||
          !t.markdown.includes("AI Engineer — Acme") ||
          !t.hydration_outcome ||
          t.hydration_outcome.focus_attempted !== true ||
          t.hydration_outcome.focus_restored !== true ||
          t.hydration_outcome.hydrated !== true ||
          env.updateLog.length !== 2 ||
          env.updateLog[0].id !== 201 ||
          env.updateLog[1].id !== 50 ||
          tabs.find((x) => x.id === 50).active !== true
        ) {
          throw new Error(`Test 31b HiringCafe focus-and-restore failed: ${JSON.stringify({ t, updateLog: env.updateLog })}`);
        }
      }

      // 31c. Ashby /application ("complete") hydrates during pre-extraction SPA wait with zero focus flip
      {
        const tabs = [
          { id: 51, windowId: 1, index: 0, title: "Notes", url: "https://example.com", active: true, pinned: false, status: "complete", groupId: -1 },
          { id: 202, windowId: 1, index: 1, title: "Apply", url: "https://jobs.ashbyhq.com/acme/123/application", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const env = createHydrationSwEnv({
          tabsState: tabs,
          onProbe: (_tab, n) => (n >= 3 ? { ready: true, reason: "ashby_hydrated" } : { ready: false, reason: "ashby_hydrating" }),
          onExtract: (tab) => ({ title: "Apply", url: tab.url, markdown: "# Apply\n- Name input", char_count: 250, truncated: false, is_subframe: false }),
        });
        const out = await env.ctx.handleReadTabs({ tab_ids: [202] });
        const t = out.tabs[0];
        if (
          !t.ok ||
          env.updateLog.length !== 0 ||
          env.probeCounts.get(202) !== 3 ||
          !t.hydration_outcome ||
          t.hydration_outcome.waited !== true ||
          t.hydration_outcome.initial_ready !== true ||
          t.hydration_outcome.focus_attempted !== false ||
          t.hydration_outcome.hydrated !== true
        ) {
          throw new Error(`Test 31c Ashby pre-wait failed: ${JSON.stringify({ t, updateLog: env.updateLog, probes: env.probeCounts.get(202) })}`);
        }
      }

      // 31d. Generic "complete" SPA returning a loading shell runs bounded settle retry (no focus if it settles)
      {
        const tabs = [
          { id: 203, windowId: 1, index: 0, title: "Portal", url: "https://app.example.com/dashboard", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const env = createHydrationSwEnv({
          tabsState: tabs,
          onProbe: (_tab, n) => (n >= 2 ? { ready: true, reason: "dom_ready" } : { ready: false, reason: "spa_loading_placeholder" }),
          onExtract: (tab, n) => ({
            title: "Portal",
            url: tab.url,
            markdown: n === 1 ? "Loading your dashboard..." : "# Dashboard\nLoaded metrics and account summary.",
            char_count: n === 1 ? 25 : 48,
            truncated: false,
            is_subframe: false,
          }),
        });
        const out = await env.ctx.handleReadTabs({ tab_ids: [203] });
        const t = out.tabs[0];
        if (
          !t.ok ||
          !t.markdown.includes("Loaded metrics") ||
          env.updateLog.length !== 0 ||
          env.extractCounts.get(203) !== 2 ||
          !t.hydration_outcome ||
          t.hydration_outcome.retried !== true ||
          t.hydration_outcome.focus_attempted !== false ||
          t.hydration_outcome.hydrated !== true
        ) {
          throw new Error(`Test 31d generic settle retry failed: ${JSON.stringify({ t, updateLog: env.updateLog })}`);
        }
      }

      // 31e. Safety invariants: pinned target tab never focused, active tab never cycled, selector miss skips retry, closed prior tab handled softly
      {
        const pinnedTabs = [
          { id: 50, windowId: 1, index: 0, title: "Work", url: "https://work.example.com", active: true, pinned: false, status: "complete", groupId: -1 },
          { id: 204, windowId: 1, index: 1, title: "Pinned HC", url: "https://hiringcafe.com/saved?feed=pin", active: false, pinned: true, status: "complete", groupId: -1 },
        ];
        const pinnedEnv = createHydrationSwEnv({
          tabsState: pinnedTabs,
          onProbe: () => ({ ready: false, reason: "hiringcafe_hydrating" }),
          onExtract: (tab) => ({ title: tab.title, url: tab.url, markdown: hcLoadingText, char_count: 303, truncated: false, is_subframe: false }),
        });
        const pinnedOut = await pinnedEnv.ctx.handleReadTabs({ tab_ids: [204] });
        if (
          pinnedEnv.updateLog.length !== 0 ||
          pinnedOut.tabs[0].hydration_outcome.focus_attempted !== false ||
          pinnedOut.tabs[0].hydration_outcome.focus_skipped_reason !== "pinned_tab"
        ) {
          throw new Error(`Test 31e pinned tab invariant failed: ${JSON.stringify({ out: pinnedOut.tabs[0].hydration_outcome, updateLog: pinnedEnv.updateLog })}`);
        }

        const activeTabs = [
          { id: 205, windowId: 1, index: 0, title: "Active HC", url: "https://hiringcafe.com/saved?feed=act", active: true, pinned: false, status: "complete", groupId: -1 },
        ];
        const activeEnv = createHydrationSwEnv({
          tabsState: activeTabs,
          onProbe: () => ({ ready: false, reason: "hiringcafe_hydrating" }),
          onExtract: (tab) => ({ title: tab.title, url: tab.url, markdown: hcLoadingText, char_count: 303, truncated: false, is_subframe: false }),
        });
        const activeOut = await activeEnv.ctx.handleReadTabs({ tab_ids: [205] });
        if (
          activeEnv.updateLog.length !== 0 ||
          activeOut.tabs[0].hydration_outcome.focus_skipped_reason !== "already_active"
        ) {
          throw new Error(`Test 31e already-active invariant failed: ${JSON.stringify({ out: activeOut.tabs[0].hydration_outcome, updateLog: activeEnv.updateLog })}`);
        }

        const selectorTabs = [
          { id: 206, windowId: 1, index: 0, title: "HC", url: "https://hiringcafe.com/saved?feed=sel", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const selectorEnv = createHydrationSwEnv({
          tabsState: selectorTabs,
          onProbe: () => ({ ready: false, reason: "hiringcafe_hydrating" }),
          onExtract: (tab) => ({ title: tab.title, url: tab.url, markdown: "[No elements matched selector '.missing']", char_count: 42, selector_matched: 0, truncated: false, is_subframe: false }),
        });
        await selectorEnv.ctx.handleReadTabs({ tab_ids: [206], selector: ".missing" });
        if (selectorEnv.updateLog.length !== 0 || selectorEnv.extractCounts.get(206) !== 1) {
          throw new Error(`Test 31e selector_matched=0 should skip focus retry: ${JSON.stringify({ updateLog: selectorEnv.updateLog, extracts: selectorEnv.extractCounts.get(206) })}`);
        }

        const closedPriorTabs = [
          { id: 50, windowId: 1, index: 0, title: "Closing Tab", url: "https://closing.example.com", active: true, pinned: false, status: "complete", groupId: -1 },
          { id: 207, windowId: 1, index: 1, title: "HC", url: "https://hiringcafe.com/saved?feed=cp", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const closedPriorEnv = createHydrationSwEnv({
          tabsState: closedPriorTabs,
          throwOnGetPrior: true,
          onProbe: (tab) => (tab.active ? { ready: true, reason: "hiringcafe_hydrated" } : { ready: false, reason: "hiringcafe_hydrating" }),
          onExtract: (tab, n) => ({ title: tab.title, url: tab.url, markdown: n > 1 ? "# Feed Ready\nJob 1" : hcLoadingText, char_count: n > 1 ? 600 : 303, truncated: false, is_subframe: false }),
        });
        const closedPriorOut = await closedPriorEnv.ctx.handleReadTabs({ tab_ids: [207] });
        if (
          !closedPriorOut.tabs[0].ok ||
          closedPriorOut.tabs[0].hydration_outcome.focus_attempted !== true ||
          closedPriorOut.tabs[0].hydration_outcome.focus_restored !== false
        ) {
          throw new Error(`Test 31e closed prior tab handling failed: ${JSON.stringify(closedPriorOut.tabs[0])}`);
        }
      }

      // 31f. Concurrent Promise.all reads on 2 stuck HiringCafe tabs in the same window serialize focus-and-restore cleanly
      {
        const multiTabs = [
          { id: 70, windowId: 7, index: 0, title: "Home", url: "https://home.example.com", active: true, pinned: false, status: "complete", groupId: -1 },
          { id: 301, windowId: 7, index: 1, title: "HC Feed 1", url: "https://hiringcafe.com/saved?feed=1", active: false, pinned: false, status: "complete", groupId: -1 },
          { id: 302, windowId: 7, index: 2, title: "HC Feed 2", url: "https://hiringcafe.com/saved?feed=2", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        const hydratedIds = new Set();
        const multiEnv = createHydrationSwEnv({
          tabsState: multiTabs,
          onProbe: (tab) => {
            if (tab.active) {
              hydratedIds.add(tab.id);
              return { ready: true, reason: "hiringcafe_hydrated" };
            }
            return hydratedIds.has(tab.id)
              ? { ready: true, reason: "hiringcafe_hydrated" }
              : { ready: false, reason: "hiringcafe_hydrating" };
          },
          onExtract: (tab) => ({
            title: tab.title,
            url: tab.url,
            markdown: hydratedIds.has(tab.id) ? `# Hydrated ${tab.id}` : hcLoadingText,
            char_count: hydratedIds.has(tab.id) ? 600 : 303,
            truncated: false,
            is_subframe: false,
          }),
        });
        const multiOut = await multiEnv.ctx.handleReadTabs({ tab_ids: [301, 302] });
        const seq = multiEnv.updateLog.map((e) => e.id).join(",");
        if (
          (seq !== "301,70,302,70" && seq !== "302,70,301,70") ||
          !multiOut.tabs.every((t) => t.ok && t.markdown.includes(`Hydrated ${t.tab_id}`) && t.hydration_outcome.focus_restored === true) ||
          multiTabs.find((x) => x.id === 70).active !== true
        ) {
          throw new Error(`Test 31f per-window focus serialization failed: ${JSON.stringify({ seq, tabs: multiOut.tabs.map((x) => ({ id: x.tab_id, md: x.markdown, h: x.hydration_outcome })) })}`);
        }
      }
    }

    // ── Test 32: v1.8.0 Weird-Field Discovery, Set-of-Mark Overlay, 2D Layout Map & Screenshot Lifecycle ──
    {
      const origDoc = global.document;
      const origDocBody = origDoc.body;

      // 32a. Unlabeled icon-only buttons rescue safe hints while trash/delete icons remain strictly blocked
      const icRoot = new MockNode("html");
      const icBody = icRoot.appendChild(new MockNode("body"));
      const icMain = icBody.appendChild(new MockNode("main"));
      icMain.appendChild(new MockNode("h1", {}, "Claims Portal"));
      icMain.appendChild(new MockNode("p", {}, "Detailed claim workspace listing pending items, expanders, and policy actions for icon-control verification."));
      const safeIconBtn = icMain.appendChild(new MockNode("button", { "data-testid": "expand-claim-details" }));
      safeIconBtn.appendChild(new MockNode("svg"));
      const blockedDataIcon = icMain.appendChild(new MockNode("button", { "data-icon": "trash" }));
      blockedDataIcon.appendChild(new MockNode("svg"));
      const blockedClsIcon = icMain.appendChild(new MockNode("button", { class: "btn icon-delete" }));
      blockedClsIcon.appendChild(new MockNode("svg"));
      const bareSvgBtn = icMain.appendChild(new MockNode("button", {}));
      const bareSvg = bareSvgBtn.appendChild(new MockNode("svg"));
      bareSvg.appendChild(new MockNode("use", { href: "#icon-delete-row" }));
      global.document = attachDocumentHelpers(icRoot, "Claims Portal", icBody);
      global.window.location.href = "https://portal.example.com/claims";
      const icRes = evalFunc(15000, true);
      if (!icRes.markdown.includes("[Button (icon): expand claim details, ref=f0_")) {
        throw new Error(`Test 32a missing rescued safe icon button ref: ${icRes.markdown}`);
      }
      if (blockedDataIcon.getAttribute("data-nexus-ref") || blockedClsIcon.getAttribute("data-nexus-ref") || bareSvgBtn.getAttribute("data-nexus-ref")) {
        throw new Error("Test 32a safety violation: blocked trash/delete icon button received a ref");
      }

      // 32b. <dl><dt><dd> key-value pairing (direct + wrapped <div>) & collapsed_disclosures counting
      const dlRoot = new MockNode("html");
      const dlBody = dlRoot.appendChild(new MockNode("body"));
      const dlMain = dlBody.appendChild(new MockNode("main"));
      dlMain.appendChild(new MockNode("h1", {}, "Claim Detail"));
      dlMain.appendChild(new MockNode("p", {}, "Summary of structured policy fields rendered via definition lists and expandable disclosure panels."));
      const dlEl = dlMain.appendChild(new MockNode("dl"));
      dlEl.appendChild(new MockNode("dt", {}, "Claim Status"));
      dlEl.appendChild(new MockNode("dd", {}, "Pending Review"));
      const dlWrap = dlEl.appendChild(new MockNode("div", { class: "row" }));
      dlWrap.appendChild(new MockNode("dt", {}, "Policy ID"));
      const ddPolicy = dlWrap.appendChild(new MockNode("dd", {}, "98412-A "));
      ddPolicy.appendChild(new MockNode("button", {}, "Copy ID"));
      dlMain.appendChild(new MockNode("button", { "aria-expanded": "false" }, "More Details"));
      dlMain.appendChild(new MockNode("details", {}, ""));
      global.document = attachDocumentHelpers(dlRoot, "Claim Detail", dlBody);
      const dlRes = evalFunc(15000, true);
      if (
        !dlRes.markdown.includes("- **Claim Status:** Pending Review") ||
        !dlRes.markdown.includes("- **Policy ID:** 98412-A") ||
        !dlRes.markdown.includes("[Button: Copy ID, ref=") ||
        dlRes.form_stats.collapsed_disclosures !== 2
      ) {
        throw new Error(`Test 32b <dl> / collapsed_disclosures failed: ${JSON.stringify({ md: dlRes.markdown, stats: dlRes.form_stats })}`);
      }

      // 32c. Set-of-Mark overlay + 2D layout map (light + Shadow DOM, below-fold partition, clean removal, VM self-containment)
      const somRoot = new MockNode("html");
      const somBody = somRoot.appendChild(new MockNode("body"));
      const somNav = somBody.appendChild(new MockNode("nav", { rect: { left: 0, top: 0, width: 220, height: 760 } }));
      somNav.appendChild(new MockNode("button", { "data-nexus-ref": "f0_1", rect: { left: 20, top: 40, width: 160, height: 36 } }, "Inbox"));
      const somMain = somBody.appendChild(new MockNode("main", { rect: { left: 240, top: 0, width: 1000, height: 1600 } }));
      const host = somMain.appendChild(new MockNode("custom-input", { rect: { left: 260, top: 120, width: 300, height: 40 } }));
      const sr = host.attachShadow({ mode: "open" });
      sr.appendChild(new MockNode("input", { "data-nexus-ref": "f0_2", rect: { left: 0, top: 0, width: 0, height: 0 } }));
      somMain.appendChild(new MockNode("button", { "data-nexus-ref": "f0_3", rect: { left: 260, top: 1200, width: 140, height: 40 } }, "Load More"));
      const somDoc = attachDocumentHelpers(somRoot, "SoM Test", somBody);
      somRoot.clientWidth = 1280;
      somRoot.clientHeight = 800;
      somRoot.scrollHeight = 1600;
      somDoc.documentElement = somRoot;
      somDoc.scrollingElement = { scrollHeight: 1600 };
      somDoc.createElement = (tag) => new MockNode(tag);
      somDoc.getElementById = (id) => somBody.children.find((c) => c.id === id) || somRoot.querySelector(`#${id}`);
      global.document = somDoc;
      global.window.innerWidth = 1280;
      global.window.innerHeight = 800;
      const origRaf = global.requestAnimationFrame;
      delete global.requestAnimationFrame;

      // Test isolated VM `.toString()` serialization AND occluded-window safety
      // (a never-firing `requestAnimationFrame` stub must NOT hang `renderSetOfMarkOverlayInFrame`).
      const isolatedCtx = vm.createContext({
        document: somDoc,
        window: { innerWidth: 1280, innerHeight: 800, getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1" }) },
        requestAnimationFrame: () => 0,
        Number,
        Math,
        Set,
        Promise,
        setTimeout,
      });
      const somLayout = await vm.runInContext(`(${renderSetOfMarkOverlayInFrame.toString()})({ annotate: true, maxBadges: 90 })`, isolatedCtx);
      const hasOverlay = somBody.children.some((c) => c.id === "__nexus_som_overlay__");
      if (
        !hasOverlay ||
        somLayout.annotated_count !== 2 ||
        somLayout.below_fold_refs !== 1 ||
        somLayout.layout_archetype !== "split-pane (left-sidebar + main)" ||
        somLayout.pages_tall !== 2
      ) {
        throw new Error(`Test 32c SoM overlay/layout failed: ${JSON.stringify({ hasOverlay, somLayout })}`);
      }
      const rmOut = vm.runInContext(`(${removeSetOfMarkOverlayInFrame.toString()})()`, isolatedCtx);
      if (rmOut.removed < 1 || somBody.children.some((c) => c.id === "__nexus_som_overlay__")) {
        throw new Error(`Test 32c SoM cleanup failed: ${JSON.stringify(rmOut)}`);
      }
      if (origRaf) global.requestAnimationFrame = origRaf;

      // 32d. handleReadTabs capture_screenshot: brief focus-and-restore + unconditional cleanup even when captureVisibleTab throws
      const mkShotSwEnv = (shouldThrowCapture) => {
        const tabs = [
          { id: 1, windowId: 9, index: 0, title: "Active Tab", url: "https://work.example.com", active: true, pinned: false, status: "complete", groupId: -1 },
          { id: 10, windowId: 9, index: 1, title: "Weird Form", url: "https://portal.example.com/form", active: false, pinned: false, status: "complete", groupId: -1 },
        ];
        let removedOverlayCount = 0;
        const focusOps = [];
        const sw = {
          console,
          setTimeout,
          clearTimeout,
          Date,
          URL,
          Promise,
          Map,
          Set,
          RegExp,
          Array,
          Object,
          Number,
          String,
          Boolean,
          Math,
          module: { exports: {} },
          require: (p) => {
            if (p.includes("dom_extractor")) return { extractTabMarkdownReadOnly };
            if (p.includes("tab_actions")) return { checkSpaDomReadyInFrame, clickElementByRefInFrame, installClickPopupTrackerInMainWorld, drainClickPopupTrackerInMainWorld, hoverElementByRefInFrame, scrollTabViewportInFrame, renderSetOfMarkOverlayInFrame, removeSetOfMarkOverlayInFrame };
            if (p.includes("form_filler")) return { fillFormFieldsInFrame, triggerDeferredSearchEnterInFrame };
            return {};
          },
          chrome: {
            tabs: {
              query: async (q = {}) => tabs.filter((t) => (q.windowId === undefined || t.windowId === q.windowId) && (q.active === undefined || t.active === q.active)),
              get: async (id) => {
                const found = tabs.find((t) => t.id === id);
                if (!found) throw new Error("No tab");
                return found;
              },
              update: async (id, props) => {
                focusOps.push(id);
                if (props && props.active) {
                  for (const t of tabs) if (t.windowId === tabs.find((x) => x.id === id).windowId) t.active = t.id === id;
                }
                return tabs.find((t) => t.id === id);
              },
              captureVisibleTab: async () => {
                if (shouldThrowCapture) throw new Error("capture blocked");
                return "data:image/jpeg;base64,QUJDREVGRw==";
              },
            },
            tabGroups: { query: async () => [] },
            scripting: {
              executeScript: async ({ func }) => {
                const fnName = func && func.name;
                if (fnName === "extractTabMarkdownReadOnly") {
                  return [{ frameId: 0, result: { title: "Weird Form", url: "https://portal.example.com/form", markdown: "# Form\n`[Button: Open, ref=f0_1]`", char_count: 35, truncated: false, is_subframe: false } }];
                }
                if (fnName === "renderSetOfMarkOverlayInFrame") {
                  return [{ result: { annotated_count: 1, total_refs: 1, in_viewport_refs: 1, above_fold_refs: 0, below_fold_refs: 0, viewport_width: 1280, viewport_height: 800, scroll_height: 800, pages_tall: 1, layout_archetype: "single-column", regions: [], visible_refs: [] } }];
                }
                if (fnName === "removeSetOfMarkOverlayInFrame") {
                  removedOverlayCount += 1;
                  return [{ result: { removed: 1 } }];
                }
                return [{ result: { ready: true, reason: "dom_ready" } }];
              },
            },
          },
        };
        const bgSrc = fs.readFileSync(bgPath, "utf8");
        vm.runInNewContext(bgSrc, sw);
        return { sw, tabs, focusOps, getRemoved: () => removedOverlayCount };
      };

      const okShotEnv = mkShotSwEnv(false);
      const okShotOut = await okShotEnv.sw.handleReadTabs({ tab_ids: [10], include_refs: true, capture_screenshot: true });
      if (
        okShotOut.tabs[0].screenshot_base64 !== "QUJDREVGRw==" ||
        okShotOut.tabs[0].layout_info.annotated_count !== 1 ||
        okShotEnv.getRemoved() !== 1 ||
        okShotEnv.focusOps.join(",") !== "10,1"
      ) {
        throw new Error(`Test 32d capture_screenshot happy path failed: ${JSON.stringify({ tab: okShotOut.tabs[0], focusOps: okShotEnv.focusOps, removed: okShotEnv.getRemoved() })}`);
      }

      const errShotEnv = mkShotSwEnv(true);
      const errShotOut = await errShotEnv.sw.handleReadTabs({ tab_ids: [10], include_refs: true, capture_screenshot: true });
      if (
        errShotOut.tabs[0].screenshot_base64 !== null ||
        !String(errShotOut.tabs[0].screenshot_error || "").includes("capture blocked") ||
        errShotEnv.getRemoved() !== 1 ||
        errShotEnv.focusOps.join(",") !== "10,1"
      ) {
        throw new Error(`Test 32d error cleanup failed: ${JSON.stringify({ tab: errShotOut.tabs[0], focusOps: errShotEnv.focusOps, removed: errShotEnv.getRemoved() })}`);
      }

      global.document = origDoc;
      global.document.body = origDocBody;
    }

    // ── Test 33: v1.8.1 Combobox Deferred Search, SSR Header Hydration, SoM Occlusion & Popup Capture ──
    {
      // 33a. Combobox with placeholder "Job title or keyword" + adjacent "Search jobs" button passes search trigger,
      // defers Enter in `handleFillForm`, while POST form & mutating controls remain hard-blocked.
      const cbRoot = new MockNode("html");
      const cbBody = cbRoot.appendChild(new MockNode("body"));
      const cbBar = cbBody.appendChild(new MockNode("div", { class: "search-bar" }));
      const cbInput = cbBar.appendChild(
        new MockNode("input", {
          type: "text",
          role: "combobox",
          placeholder: "Job title or keyword",
          "aria-expanded": "true",
          "aria-controls": "job-suggestions",
          "data-nexus-ref": "f0_5",
        })
      );
      cbBar.appendChild(new MockNode("button", { "aria-label": "Search jobs" }, "Search jobs"));
      const cbList = cbBody.appendChild(new MockNode("div", { id: "job-suggestions" }));
      cbList.appendChild(new MockNode("button", { role: "option" }, "AI Engineer"));

      const postForm = cbBody.appendChild(new MockNode("form", { method: "post" }));
      postForm.appendChild(
        new MockNode("input", {
          type: "text",
          placeholder: "Job title or keyword",
          "data-nexus-ref": "f0_post",
        })
      );
      const sendBox = cbBody.appendChild(
        new MockNode("input", {
          type: "text",
          placeholder: "Send message search",
          "data-nexus-ref": "f0_mut",
        })
      );
      const origDoc33 = global.document;
      const doc33 = attachDocumentHelpers(cbRoot, "HiringCafe", cbBody);
      doc33.getElementById = (id) => (id === "job-suggestions" ? cbList : null);
      global.document = doc33;

      const cbEvents = [];
      cbInput.dispatchEvent = (evt) => {
        cbEvents.push(evt.type + (evt.key ? `:${evt.key}` : ""));
        return true;
      };
      sendBox.dispatchEvent = () => true;

      const deferredOut = evalFillFunc({ f0_5: "AI Engineer", f0_post: "x", f0_mut: "y" }, { submit_search: true, defer_search_enter: true });
      if (
        deferredOut.f0_5.status !== "filled" ||
        deferredOut.f0_5.search_deferred !== true ||
        cbEvents.some((e) => e.endsWith(":Enter")) ||
        deferredOut.f0_post.trigger_status !== "blocked" ||
        deferredOut.f0_mut.trigger_status !== "blocked"
      ) {
        throw new Error(`Test 33a deferred combobox fill failed: ${JSON.stringify({ deferredOut, cbEvents })}`);
      }

      // Verify `handleFillForm` invokes phase-2 `triggerDeferredSearchEnterInFrame` after macrotask settle
      const fillCallOrder = [];
      const fillSw = {
        console,
        setTimeout,
        clearTimeout,
        Date,
        URL,
        Promise,
        Map,
        Set,
        RegExp,
        Array,
        Object,
        Number,
        String,
        Boolean,
        Math,
        module: { exports: {} },
        require: (p) => {
          if (p.includes("dom_extractor")) return { extractTabMarkdownReadOnly };
          if (p.includes("tab_actions")) return { checkSpaDomReadyInFrame, clickElementByRefInFrame, installClickPopupTrackerInMainWorld, drainClickPopupTrackerInMainWorld, hoverElementByRefInFrame, scrollTabViewportInFrame, renderSetOfMarkOverlayInFrame, removeSetOfMarkOverlayInFrame };
          if (p.includes("form_filler")) return { fillFormFieldsInFrame, triggerDeferredSearchEnterInFrame };
          return {};
        },
        chrome: {
          tabs: { get: async () => ({ id: 55, title: "HiringCafe", url: "https://hiringcafe.com/" }) },
          scripting: {
            executeScript: async ({ func, args }) => {
              const name = func && func.name;
              fillCallOrder.push(name);
              if (name === "fillFormFieldsInFrame") {
                return [{ result: { f0_5: { ref: "f0_5", status: "filled", tag: "INPUT", label: "Job title or keyword", new_value: "AI Engineer", search_deferred: true } } }];
              }
              if (name === "triggerDeferredSearchEnterInFrame") {
                return [{ result: vm.runInContext(`(${triggerDeferredSearchEnterInFrame.toString()})(${JSON.stringify(args[0])})`, vm.createContext({ document: doc33, window: { getComputedStyle: () => ({ display: "block", visibility: "visible" }) }, Event: global.Event, Map, Set, Array, Boolean })) }];
              }
              return [{ result: {} }];
            },
          },
        },
      };
      vm.runInNewContext(fs.readFileSync(bgPath, "utf8"), fillSw);
      const swFillRes = await fillSw.handleFillForm({ tab_id: 55, fields: { f0_5: "AI Engineer" }, submit_search: true });
      if (
        fillCallOrder.join(",") !== "fillFormFieldsInFrame,triggerDeferredSearchEnterInFrame" ||
        swFillRes.search_triggered_count !== 1 ||
        swFillRes.results[0].trigger_method !== "deferred_enter_event" ||
        swFillRes.results[0].autocomplete_open !== true ||
        !cbEvents.includes("keydown:Enter")
      ) {
        throw new Error(`Test 33a handleFillForm deferred trigger failed: ${JSON.stringify({ fillCallOrder, swFillRes, cbEvents })}`);
      }

      // 33b. HiringCafe SSR header control hydration check
      const hcNoInput = new MockNode("body");
      hcNoInput.appendChild(new MockNode("div", {}, "Job title or keyword Location Search jobs"));
      hcNoInput.appendChild(new MockNode("a", { href: "https://hiringcafe.com/job/123" }, "Engineer"));
      const hcNoInputRes = vm.runInContext(
        `(${checkSpaDomReadyInFrame.toString()})()`,
        vm.createContext({
          document: { readyState: "complete", body: hcNoInput, querySelector: (s) => hcNoInput.querySelector(s), querySelectorAll: (s) => hcNoInput.querySelectorAll(s) },
          window: { location: { href: "https://hiringcafe.com/" }, getComputedStyle: () => ({ display: "block", visibility: "visible" }) },
        })
      );
      if (hcNoInputRes.ready !== false || hcNoInputRes.reason !== "hiringcafe_hydrating_controls") {
        throw new Error(`Test 33b SSR unhydrated control check failed: ${JSON.stringify(hcNoInputRes)}`);
      }
      hcNoInput.appendChild(new MockNode("input", { type: "text", role: "combobox" }));
      const hcWithInputRes = vm.runInContext(
        `(${checkSpaDomReadyInFrame.toString()})()`,
        vm.createContext({
          document: { readyState: "complete", body: hcNoInput, querySelector: (s) => hcNoInput.querySelector(s), querySelectorAll: (s) => hcNoInput.querySelectorAll(s) },
          window: { location: { href: "https://hiringcafe.com/" }, getComputedStyle: () => ({ display: "block", visibility: "visible" }) },
        })
      );
      if (hcWithInputRes.ready !== true || hcWithInputRes.reason !== "hiringcafe_hydrated") {
        throw new Error(`Test 33b hydrated control check failed: ${JSON.stringify(hcWithInputRes)}`);
      }

      // 33c. SoM z-index occlusion filter skips covered background buttons while keeping popover options & visible header controls
      const occRoot = new MockNode("html");
      const occBody = occRoot.appendChild(new MockNode("body"));
      const bgBtn = occBody.appendChild(new MockNode("button", { "data-nexus-ref": "f0_bg", rect: { left: 100, top: 200, width: 140, height: 36 } }, "Hidden Behind Popover"));
      const popOpt = occBody.appendChild(new MockNode("button", { role: "option", "data-nexus-ref": "f0_pop", rect: { left: 90, top: 190, width: 240, height: 60 } }, "AI Engineer"));
      const visBtn = occBody.appendChild(new MockNode("button", { "data-nexus-ref": "f0_vis", rect: { left: 500, top: 20, width: 100, height: 36 } }, "Search jobs"));
      const occDoc = attachDocumentHelpers(occRoot, "Occlusion", occBody);
      occDoc.documentElement = occRoot;
      occDoc.scrollingElement = { scrollHeight: 800 };
      occDoc.createElement = (tag) => new MockNode(tag);
      occDoc.getElementById = (id) => occBody.children.find((c) => c.id === id) || null;
      occDoc.elementFromPoint = (x, y) => {
        if (x >= 90 && x <= 330 && y >= 190 && y <= 250) return popOpt;
        if (x >= 500 && x <= 600 && y >= 20 && y <= 56) return visBtn;
        return occBody;
      };
      const occLayout = await vm.runInContext(
        `(${renderSetOfMarkOverlayInFrame.toString()})({ annotate: true, maxBadges: 90 })`,
        vm.createContext({
          document: occDoc,
          window: { innerWidth: 1280, innerHeight: 800, getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1" }) },
          Number, Math, Set, Promise, setTimeout,
        })
      );
      const visRefs = occLayout.visible_refs.map((r) => r.ref).sort().join(",");
      if (occLayout.occluded_refs !== 1 || occLayout.annotated_count !== 2 || visRefs !== "f0_pop,f0_vis") {
        throw new Error(`Test 33c SoM occlusion filter failed: ${JSON.stringify(occLayout)}`);
      }
      bgBtn.getAttribute("data-nexus-ref"); // lint keep

      // 33d. MAIN-world window.open popup tracker captures blocked popup URL and restores window.open + child-tab detection
      const mkPopupSwEnv = ({ spawnChildTab }) => {
        const origOpen = () => null;
        const mainWin = { open: origOpen, location: { href: "https://hiringcafe.com/job/daisy" } };
        const mainCtx = vm.createContext({ window: mainWin, URL, setTimeout, clearTimeout, Array, String });
        let tabsList = [
          { id: 10, windowId: 1, index: 0, title: "Daisy", url: "https://hiringcafe.com/job/daisy", active: true, pinned: false, status: "complete", groupId: -1 },
        ];
        const sw = {
          console, setTimeout, clearTimeout, Date, URL, Promise, Map, Set, RegExp, Array, Object, Number, String, Boolean, Math,
          module: { exports: {} },
          require: (p) => {
            if (p.includes("dom_extractor")) return { extractTabMarkdownReadOnly };
            if (p.includes("tab_actions")) return { checkSpaDomReadyInFrame, clickElementByRefInFrame, installClickPopupTrackerInMainWorld, drainClickPopupTrackerInMainWorld, hoverElementByRefInFrame, scrollTabViewportInFrame, renderSetOfMarkOverlayInFrame, removeSetOfMarkOverlayInFrame };
            if (p.includes("form_filler")) return { fillFormFieldsInFrame, triggerDeferredSearchEnterInFrame };
            return {};
          },
          chrome: {
            tabs: {
              query: async () => tabsList.map((t) => ({ ...t })),
              get: async (id) => tabsList.find((t) => t.id === id),
            },
            tabGroups: { query: async () => [] },
            scripting: {
              executeScript: async ({ func, world }) => {
                const fnName = func && func.name;
                if (world === "MAIN" && fnName === "installClickPopupTrackerInMainWorld") {
                  return [{ result: vm.runInContext(`(${installClickPopupTrackerInMainWorld.toString()})()`, mainCtx) }];
                }
                if (world === "MAIN" && fnName === "drainClickPopupTrackerInMainWorld") {
                  return [{ result: vm.runInContext(`(${drainClickPopupTrackerInMainWorld.toString()})()`, mainCtx) }];
                }
                if (fnName === "clickElementByRefInFrame") {
                  mainWin.open("https://jobs.ashbyhq.com/daisy/abc", "_blank");
                  if (spawnChildTab) {
                    tabsList.push({ id: 99, windowId: 1, index: 1, openerTabId: 10, title: "Ashby", url: "https://jobs.ashbyhq.com/daisy/abc", active: false, pinned: false, status: "complete", groupId: -1 });
                  }
                  return [{ frameId: 0, result: { found: true, ref: "f0_2", status: "clicked", tag: "button", label: "Apply directly on employer's site" } }];
                }
                if (fnName === "extractTabMarkdownReadOnly") {
                  return [{ frameId: 0, result: { title: "Daisy", url: "https://hiringcafe.com/job/daisy", markdown: "# Daisy", char_count: 7, truncated: false, is_subframe: false } }];
                }
                return [{ result: { ready: true, reason: "dom_ready" } }];
              },
            },
          },
        };
        vm.runInNewContext(fs.readFileSync(bgPath, "utf8"), sw);
        return { sw, mainWin, origOpen };
      };

      const blockedEnv = mkPopupSwEnv({ spawnChildTab: false });
      const blockedOut = await blockedEnv.sw.handleReadTabs({ tab_ids: [10], include_refs: true, click_ref: "f0_2" });
      if (
        blockedOut.tabs[0].click_outcome.popup_blocked_url !== "https://jobs.ashbyhq.com/daisy/abc" ||
        blockedEnv.mainWin.open !== blockedEnv.origOpen
      ) {
        throw new Error(`Test 33d blocked popup capture/restore failed: ${JSON.stringify(blockedOut.tabs[0].click_outcome)}`);
      }

      const childEnv = mkPopupSwEnv({ spawnChildTab: true });
      const childOut = await childEnv.sw.handleReadTabs({ tab_ids: [10], include_refs: true, click_ref: "f0_2" });
      if (
        childOut.tabs[0].click_outcome.opened_tab_id !== 99 ||
        childOut.tabs[0].click_outcome.opened_url !== "https://jobs.ashbyhq.com/daisy/abc" ||
        childEnv.mainWin.open !== childEnv.origOpen
      ) {
        throw new Error(`Test 33d child tab detection failed: ${JSON.stringify(childOut.tabs[0].click_outcome)}`);
      }

      global.document = origDoc33;
    }

    // ── Test 34: v1.8.2 Checkbox Hydration False-Positive Guard & Card Action Link `[ref]` Stamping ──
    {
      // 34a. HiringCafe saved-search checkbox must NOT satisfy SSR text/combobox input hydration check
      const hcChkBody = new MockNode("body");
      hcChkBody.appendChild(new MockNode("div", {}, "Job title or keyword Location Search jobs"));
      hcChkBody.appendChild(new MockNode("input", { type: "checkbox" }));
      hcChkBody.appendChild(new MockNode("a", { href: "https://hiringcafe.com/job/123" }, "Engineer"));
      const hcChkRes = vm.runInContext(
        `(${checkSpaDomReadyInFrame.toString()})()`,
        vm.createContext({
          document: { readyState: "complete", body: hcChkBody, querySelector: (s) => hcChkBody.querySelector(s), querySelectorAll: (s) => hcChkBody.querySelectorAll(s) },
          window: { location: { href: "https://hiringcafe.com/" }, getComputedStyle: () => ({ display: "block", visibility: "visible" }) },
        })
      );
      if (hcChkRes.ready !== false || hcChkRes.reason !== "hiringcafe_hydrating_controls") {
        throw new Error(`Test 34a checkbox falsely satisfied control hydration: ${JSON.stringify(hcChkRes)}`);
      }
      hcChkBody.appendChild(new MockNode("input", { type: "text", role: "combobox" }));
      const hcTextRes = vm.runInContext(
        `(${checkSpaDomReadyInFrame.toString()})()`,
        vm.createContext({
          document: { readyState: "complete", body: hcChkBody, querySelector: (s) => hcChkBody.querySelector(s), querySelectorAll: (s) => hcChkBody.querySelectorAll(s) },
          window: { location: { href: "https://hiringcafe.com/" }, getComputedStyle: () => ({ display: "block", visibility: "visible" }) },
        })
      );
      if (hcTextRes.ready !== true || hcTextRes.reason !== "hiringcafe_hydrated") {
        throw new Error(`Test 34a text combobox failed to satisfy hydration: ${JSON.stringify(hcTextRes)}`);
      }

      // 34b. Standalone card link gets `[ref=f0_...]`; mid-sentence prose link & opacity-0 hover link stay unstamped
      const origDoc34 = global.document;
      const clRoot = new MockNode("html");
      const clBody = clRoot.appendChild(new MockNode("body"));
      const clMain = clBody.appendChild(new MockNode("main"));
      const cardDiv = clMain.appendChild(new MockNode("div", { class: "job-card" }));
      cardDiv.appendChild(new MockNode("h2", {}, "AI Engineer"));
      const cardLink = cardDiv.appendChild(new MockNode("a", { href: "https://hiringcafe.com/job/ai-1" }, "Job Posting"));
      const proseP = clMain.appendChild(new MockNode("p", {}, "Learn more about modern engineering culture and benefits inside our "));
      const proseLink = proseP.appendChild(new MockNode("a", { href: "https://hiringcafe.com/about" }, "about page"));
      proseP.appendChild(new MockTextNode(" which explains our mission in complete detail."));
      const hoverHiddenLink = cardDiv.appendChild(
        new MockNode("a", { href: "https://jobs.lever.co/acme/99", style: { opacity: "0" } }, "Apply Directly")
      );
      global.window.location.href = "https://hiringcafe.com/classic";
      global.document = attachDocumentHelpers(clRoot, "HiringCafe", clBody);
      const clOut = evalFunc(15000, true);
      const cardRef = cardLink.getAttribute("data-nexus-ref");
      if (!cardRef || !clOut.markdown.includes(`[Job Posting](https://hiringcafe.com/job/ai-1) \`[ref=${cardRef}]\``)) {
        throw new Error(`Test 34b standalone card link missing ref: ${clOut.markdown}`);
      }
      if (proseLink.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 34b inline mid-sentence prose link should NOT get a SoM ref");
      }
      if (hoverHiddenLink.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 34b opacity-0 hover-hidden link should NOT get a SoM ref");
      }
      global.document = origDoc34;
    }

    // ── Test 35: Browser Bridge v1.9.0 — Hidden file inputs, DataTransfer attachment, two-tier allowSave & LinkedIn SDUI ──
    {
      // 35a. Extension version bumped to 1.9.7
      if (BRIDGE_VERSION !== "1.9.7") {
        throw new Error(`Test 35a expected BRIDGE_VERSION '1.9.7', got '${BRIDGE_VERSION}'`);
      }

      // 35b. Hidden <input type="file"> inside visible wrapper is stamped; hidden wrapper stays excluded
      const origDoc35 = global.document;
      const fRoot = new MockNode("html");
      const fBody = fRoot.appendChild(new MockNode("body"));
      const fForm = fBody.appendChild(new MockNode("form", { method: "post" }));
      const visDrop = fForm.appendChild(new MockNode("div", { class: "dropzone" }));
      const visFileInput = visDrop.appendChild(
        new MockNode("input", {
          type: "file",
          id: "resume_file",
          accept: ".pdf,.docx",
          "aria-label": "Upload resume",
          style: { display: "none" },
        })
      );
      const browseBtn = visDrop.appendChild(new MockNode("button", { type: "button" }, "browse"));
      const hiddenWrap = fForm.appendChild(new MockNode("div", { style: { display: "none" } }));
      const hiddenFileInput = hiddenWrap.appendChild(new MockNode("input", { type: "file", id: "secret_hidden" }));
      const saveBtn = fForm.appendChild(new MockNode("button", { type: "submit" }, "Save"));
      const applyBtn = fForm.appendChild(new MockNode("button", { type: "submit" }, "Apply Now"));
      const sendBtn = fForm.appendChild(new MockNode("button", { type: "button" }, "Send"));
      const payBtn = fForm.appendChild(new MockNode("button", { type: "button" }, "Pay Now"));
      const deleteBtn = fForm.appendChild(new MockNode("button", { type: "button" }, "Delete"));

      global.document = attachDocumentHelpers(fRoot, "Upload Test", fBody);

      // Default allowSave = false: Save stays blocked, file input IS stamped
      const mdDefault = evalFunc(15000, true, null, null, false);
      const fileRef = visFileInput.getAttribute("data-nexus-ref");
      const browseRef = browseBtn.getAttribute("data-nexus-ref");
      if (!fileRef || !mdDefault.markdown.includes(`[Input (file): ref=${fileRef}, label="Upload resume", accept=".pdf,.docx"]`)) {
        throw new Error(`Test 35b visible-wrapped hidden file input not stamped: ${mdDefault.markdown}`);
      }
      if (hiddenFileInput.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 35b file input inside hidden wrapper must NOT be stamped");
      }
      if (saveBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 35b Save button must stay blocked when allowSave=false");
      }

      // allowSave = true: Save IS stamped with (save-gated); Apply/Send/Pay/Delete STAY hard-blocked
      const mdAllowSave = evalFunc(15000, true, null, null, true);
      const saveRef = saveBtn.getAttribute("data-nexus-ref");
      if (!saveRef || !mdAllowSave.markdown.includes(`Save (save-gated), ref=${saveRef}`)) {
        throw new Error(`Test 35b Save button missing (save-gated) ref when allowSave=true: ${mdAllowSave.markdown}`);
      }
      for (const [nm, node] of [
        ["Apply Now", applyBtn],
        ["Send", sendBtn],
        ["Pay Now", payBtn],
        ["Delete", deleteBtn],
      ]) {
        if (node.getAttribute("data-nexus-ref") !== null) {
          throw new Error(`Test 35b '${nm}' must remain hard-blocked even with allowSave=true`);
        }
      }

      // 35c. clickElementByRefInFrame two-tier gating (allowSave=false blocks Save; allowSave=true clicks Save inside file form)
      let saveClicks = 0;
      saveBtn.click = () => {
        saveClicks += 1;
      };
      const blkRes = evalClick(saveRef, false);
      if (blkRes.status !== "blocked" || saveClicks !== 0) {
        throw new Error(`Test 35c Save should be blocked when allowSave=false: ${JSON.stringify(blkRes)}`);
      }
      const okRes = evalClick(saveRef, true);
      if (okRes.status !== "clicked" || okRes.save_gated !== true || saveClicks !== 1) {
        throw new Error(`Test 35c Save should click with save_gated=true when allowSave=true: ${JSON.stringify(okRes)}`);
      }

      // Password form MUST keep Save blocked even with allowSave=true
      const pwForm = fBody.appendChild(new MockNode("form", { method: "post" }));
      pwForm.appendChild(new MockNode("input", { type: "password", name: "pw" }));
      const pwSave = pwForm.appendChild(new MockNode("button", { type: "submit" }, "Save"));
      pwSave.setAttribute("data-nexus-ref", "f0_pwsave");
      const pwClk = evalClick("f0_pwsave", true);
      if (pwClk.status !== "blocked") {
        throw new Error(`Test 35c password-form Save must remain blocked even with allowSave=true: ${JSON.stringify(pwClk)}`);
      }

      // 35d. fillFormFieldsInFrame blocks string fields on file inputs, attaches options.files on direct & browse wrapper refs
      const freshFileRef = visFileInput.getAttribute("data-nexus-ref");
      const freshBrowseRef = browseBtn.getAttribute("data-nexus-ref");
      const strBlock = evalFillFunc({ [freshFileRef]: "C:/Users/Willi/Downloads/resume.pdf" });
      if (strBlock[freshFileRef].status !== "blocked" || !strBlock[freshFileRef].reason.includes("files")) {
        throw new Error(`Test 35d string fill on file input must stay blocked: ${JSON.stringify(strBlock)}`);
      }
      const pdfB64 = Buffer.from("%PDF-1.4\n%test\n").toString("base64");
      const filePayload = {
        filename: "William_Volodarsky_Resume_Technical.pdf",
        mime_type: "application/pdf",
        data_base64: pdfB64,
        size_bytes: 15,
      };
      const fileFillDirect = evalFillFunc({}, { files: { [freshFileRef]: filePayload } });
      if (
        fileFillDirect[freshFileRef].status !== "filled" ||
        fileFillDirect[freshFileRef].fill_method !== "file_datatransfer" ||
        !visFileInput.files ||
        visFileInput.files.length !== 1
      ) {
        throw new Error(`Test 35d direct file DataTransfer fill failed: ${JSON.stringify(fileFillDirect)}`);
      }
      if (!freshBrowseRef) throw new Error("Test 35d browse button ref missing");
      const fileFillBrowse = evalFillFunc({}, { files: { [freshBrowseRef]: filePayload } });
      if (
        fileFillBrowse[freshBrowseRef].status !== "filled" ||
        fileFillBrowse[freshBrowseRef].fill_method !== "file_datatransfer"
      ) {
        throw new Error(`Test 35d browse-wrapper file fill failed: ${JSON.stringify(fileFillBrowse)}`);
      }

      // 35e. LinkedIn SDUI loader detection & scroll fallback to document.scrollingElement
      const liBody = new MockNode("body");
      const liMain = liBody.appendChild(new MockNode("main"));
      liMain.appendChild(new MockNode("div", { class: "artdeco-loader" }));
      const liRes = vm.runInContext(
        `(${checkSpaDomReadyInFrame.toString()})()`,
        vm.createContext({
          document: {
            readyState: "complete",
            body: liBody,
            querySelector: (s) => liBody.querySelector(s),
            querySelectorAll: (s) => liBody.querySelectorAll(s),
          },
          window: {
            location: { href: "https://www.linkedin.com/in/williamvolodarsky/details/education/" },
            getComputedStyle: () => ({ display: "block", visibility: "visible" }),
          },
        })
      );
      if (liRes.ready !== false || liRes.reason !== "linkedin_hydrating") {
        throw new Error(`Test 35e LinkedIn loader not detected: ${JSON.stringify(liRes)}`);
      }

      // Scroll fallback test: stuck nested container -> document-fallback
      const scBody = new MockNode("body");
      const stuckDiv = scBody.appendChild(new MockNode("div", { scrollHeight: 1500, clientHeight: 500, scrollTop: 0 }));
      Object.defineProperty(stuckDiv, "scrollTop", {
        get: () => 0,
        set: () => {},
        configurable: true,
      });
      const fakeDocEl = { scrollTop: 0, scrollHeight: 2400, clientHeight: 800, dispatchEvent: () => {} };
      const origScrollDoc = global.document;
      const origScrollWin = global.window;
      global.document = {
        body: scBody,
        scrollingElement: fakeDocEl,
        documentElement: fakeDocEl,
        querySelector: (s) => (s === "mws-message-wrapper, [data-e2e-message-wrapper]" ? null : scBody.querySelector(s)),
        querySelectorAll: (s) => scBody.querySelectorAll(s),
      };
      global.window = {
        innerWidth: 1280,
        getComputedStyle: () => ({ overflowY: "auto", display: "block", visibility: "visible" }),
        scrollTo: (_x, y) => {
          fakeDocEl.scrollTop = y;
        },
      };
      await evalScroll("down", 1);
      global.document = origScrollDoc;
      global.window = origScrollWin;
      if (fakeDocEl.scrollTop <= 0) {
        throw new Error(`Test 35e document scroll fallback did not advance scrollTop: ${fakeDocEl.scrollTop}`);
      }

      // 35f. Self-contained .toString() VM compilation check (zero syntax or closure errors)
      for (const [fnName, fn] of [
        ["extractTabMarkdownReadOnly", evalFunc],
        ["fillFormFieldsInFrame", evalFillFunc],
        ["clickElementByRefInFrame", evalClick],
        ["checkSpaDomReadyInFrame", checkSpaDomReadyInFrame],
        ["scrollTabViewportInFrame", evalScroll],
      ]) {
        new vm.Script(`(${fn.toString()})`, { filename: `${fnName}.js` });
      }

      global.document = origDoc35;
    }

    // ── Test 36: Browser Bridge v1.9.1 — Custom hidden checkboxes, <body aria-hidden>, closed Shadow DOM, React _valueTracker+blur, Continue & allowRemoveItem ──
    {
      const origDoc36 = global.document;
      const origChrome36 = global.chrome;

      // 36a. <body aria-hidden="true"> + custom hidden checkbox + closed Shadow DOM + Continue/OAuth + scoped Remove
      const cRoot = new MockNode("html");
      const cBody = cRoot.appendChild(new MockNode("body", { "aria-hidden": "true" }));
      const cMain = cBody.appendChild(new MockNode("main"));
      const chkWrap = cMain.appendChild(new MockNode("div", { class: "custom-toggle" }));
      const hiddenChk = chkWrap.appendChild(
        new MockNode("input", { type: "checkbox", id: "curr_work", style: { opacity: "0" } })
      );
      chkWrap.appendChild(new MockNode("label", { for: "curr_work" }, "I currently work here"));
      const contBtn = cMain.appendChild(new MockNode("button", { type: "submit" }, "Continue"));
      const oauthBtn = cMain.appendChild(new MockNode("button", { type: "button" }, "Continue with Google"));
      const remItemBtn = cMain.appendChild(new MockNode("button", { type: "button" }, "Remove"));
      const delAcctBtn = cMain.appendChild(new MockNode("button", { type: "button" }, "Delete Account"));

      // Simulated closed Shadow DOM host (node.shadowRoot is null; chrome.dom.openOrClosedShadowRoot returns it)
      const closedHost = cMain.appendChild(new MockNode("my-closed-modal"));
      const closedRoot = new MockNode("#shadow-root", { host: closedHost, nodeType: 11 });
      closedRoot.getElementById = (id) => closedRoot.querySelector(`#${id}`);
      const closedInput = closedRoot.appendChild(new MockNode("input", { type: "text", "aria-label": "Closed Title", value: "Old" }));
      const closedSave = closedRoot.appendChild(new MockNode("button", { type: "button" }, "Save"));
      closedHost.shadowRoot = null;
      const closedMap = new WeakMap([[closedHost, closedRoot]]);
      global.chrome = { dom: { openOrClosedShadowRoot: (n) => closedMap.get(n) || null } };
      global.document = attachDocumentHelpers(cRoot, "v1.9.1 Test", cBody);

      const md191 = evalFunc(15000, true, null, null, true, true);
      const chkRef = hiddenChk.getAttribute("data-nexus-ref");
      const contRef = contBtn.getAttribute("data-nexus-ref");
      const remRef = remItemBtn.getAttribute("data-nexus-ref");
      const closedInputRef = closedInput.getAttribute("data-nexus-ref");
      const closedSaveRef = closedSave.getAttribute("data-nexus-ref");

      if (!chkRef || !md191.markdown.includes(`[ ] [ref=${chkRef}] I currently work here`)) {
        throw new Error(`Test 36a hidden checkbox missing ref/label: ${md191.markdown}`);
      }
      if (!contRef || !md191.markdown.includes(`Continue (save-gated), ref=${contRef}`)) {
        throw new Error(`Test 36a Continue button missing (save-gated) ref: ${md191.markdown}`);
      }
      if (oauthBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 36a Continue with Google must stay hard-blocked");
      }
      if (!remRef || !md191.markdown.includes(`Remove (remove-gated), ref=${remRef}`)) {
        throw new Error(`Test 36a Remove item button missing (remove-gated) ref: ${md191.markdown}`);
      }
      if (delAcctBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 36a Delete Account must stay hard-blocked even with allowRemoveItem=true");
      }
      if (!closedInputRef || !closedSaveRef) {
        throw new Error(`Test 36a closed Shadow DOM not pierced: input=${closedInputRef} save=${closedSaveRef}`);
      }

      // 36b. Checkbox toggle + React _valueTracker + blur/focusout inside closed Shadow DOM
      const trackerCalls = [];
      closedInput._valueTracker = { setValue: (v) => trackerCalls.push(v) };
      const fill191 = evalFillFunc({ [chkRef]: true, [closedInputRef]: "New Title" });
      if (fill191[chkRef].status !== "filled" || !hiddenChk.checked) {
        throw new Error(`Test 36b hidden checkbox toggle failed: ${JSON.stringify(fill191[chkRef])}`);
      }
      if (fill191[closedInputRef].status !== "filled" || closedInput.value !== "New Title") {
        throw new Error(`Test 36b closed Shadow DOM input fill failed: ${JSON.stringify(fill191[closedInputRef])}`);
      }
      if (trackerCalls[0] !== "Old") {
        throw new Error(`Test 36b React _valueTracker not reset to previous value: ${JSON.stringify(trackerCalls)}`);
      }
      if (!closedInput._dispatchedEvents.includes("blur") || !closedInput._dispatchedEvents.includes("focusout")) {
        throw new Error(`Test 36b blur/focusout not dispatched: ${JSON.stringify(closedInput._dispatchedEvents)}`);
      }

      // 36c. Click checks: Continue (allowSave=true), Remove (allowRemoveItem=true), Delete Account blocked
      let contClicks = 0;
      let remClicks = 0;
      contBtn.click = () => { contClicks += 1; };
      remItemBtn.click = () => { remClicks += 1; };
      const contRes = evalClick(contRef, true, false);
      if (contRes.status !== "clicked" || contClicks !== 1) {
        throw new Error(`Test 36c Continue click failed: ${JSON.stringify(contRes)}`);
      }
      const remBlk = evalClick(remRef, true, false);
      if (remBlk.status !== "blocked" || remClicks !== 0) {
        throw new Error(`Test 36c Remove must be blocked when allowRemoveItem=false: ${JSON.stringify(remBlk)}`);
      }
      const remOk = evalClick(remRef, true, true);
      if (remOk.status !== "clicked" || remOk.remove_gated !== true || remClicks !== 1) {
        throw new Error(`Test 36c Remove should click with allowRemoveItem=true: ${JSON.stringify(remOk)}`);
      }
      delAcctBtn.setAttribute("data-nexus-ref", "f0_delacct");
      const daBlk = evalClick("f0_delacct", true, true);
      if (daBlk.status !== "blocked") {
        throw new Error(`Test 36c Delete Account must remain hard-blocked: ${JSON.stringify(daBlk)}`);
      }

      global.document = origDoc36;
      global.chrome = origChrome36;
    }

    // ── Test 37: Browser Bridge v1.9.2 — Autocomplete-safe blur, MAIN-world React _valueTracker sync, and focus_tab extraction ──
    {
      const { syncFilledTextControlsInMainWorld } = require(formFillerPath);
      const origDoc37 = global.document;

      // 37a. Autocomplete-like <input> skips blur by default; blur_after_fill overrides work both ways
      const tRoot = new MockNode("html");
      const tBody = tRoot.appendChild(new MockNode("body"));
      const compInput = tBody.appendChild(
        new MockNode("input", {
          type: "text",
          placeholder: "Type company name",
          autocomplete: "off",
          "data-nexus-ref": "f0_comp",
          value: "",
        })
      );
      const plainInput = tBody.appendChild(
        new MockNode("input", {
          type: "text",
          "aria-label": "Headline",
          "data-nexus-ref": "f0_hl",
          value: "Old",
        })
      );
      global.document = attachDocumentHelpers(tRoot, "v1.9.2 Test", tBody);

      const resDefault = evalFillFunc({ f0_comp: "Nexus", f0_hl: "New" });
      if (resDefault.f0_comp.blurred !== false || compInput._dispatchedEvents.includes("blur") || compInput._dispatchedEvents.includes("focusout")) {
        throw new Error(`Test 37a typeahead input should skip blur by default: ${JSON.stringify(resDefault.f0_comp)} events=${JSON.stringify(compInput._dispatchedEvents)}`);
      }
      if (resDefault.f0_comp.prev_value !== "" || resDefault.f0_hl.prev_value !== "Old") {
        throw new Error(`Test 37a missing prev_value for MAIN-world sync: ${JSON.stringify(resDefault)}`);
      }
      if (resDefault.f0_hl.blurred !== true || !plainInput._dispatchedEvents.includes("blur") || !plainInput._dispatchedEvents.includes("focusout")) {
        throw new Error(`Test 37a plain input should still blur by default: ${JSON.stringify(resDefault.f0_hl)}`);
      }

      compInput._dispatchedEvents = [];
      const resForceBlur = evalFillFunc({ f0_comp: "Nexus Labs" }, { blur_after_fill: true });
      if (resForceBlur.f0_comp.blurred !== true || !compInput._dispatchedEvents.includes("blur")) {
        throw new Error(`Test 37a blur_after_fill=true must force blur: ${JSON.stringify(resForceBlur.f0_comp)}`);
      }

      plainInput._dispatchedEvents = [];
      const resNoBlur = evalFillFunc({ f0_hl: "Draft" }, { blur_after_fill: false });
      if (resNoBlur.f0_hl.blurred !== false || plainInput._dispatchedEvents.includes("blur")) {
        throw new Error(`Test 37a blur_after_fill=false must suppress blur: ${JSON.stringify(resNoBlur.f0_hl)}`);
      }

      // 37b. Isolated VM execution of syncFilledTextControlsInMainWorld (zero outer-scope closures)
      new vm.Script(`(${syncFilledTextControlsInMainWorld.toString()})`, { filename: "syncFilledTextControlsInMainWorld.js" });
      const mwTrackerCalls = [];
      const mwEvents = [];
      const mwEl = {
        tagName: "INPUT",
        value: "Old",
        _valueTracker: { setValue: (v) => mwTrackerCalls.push(v) },
        blur: () => mwEvents.push("blur_fn"),
        dispatchEvent: (e) => mwEvents.push(e.type),
      };
      const mwCtx = vm.createContext({
        document: {
          querySelector: (s) => (s === '[data-nexus-ref="f0_mw"]' ? mwEl : null),
          querySelectorAll: () => [],
        },
        Set,
        Event: function Event(type, init) { this.type = type; Object.assign(this, init); },
        InputEvent: function InputEvent(type, init) { this.type = type; Object.assign(this, init); },
        FocusEvent: function FocusEvent(type, init) { this.type = type; Object.assign(this, init); },
        console,
      });
      const mwOut = vm.runInContext(
        `(${syncFilledTextControlsInMainWorld.toString()})([{"ref":"f0_mw","prev_value":"Old","new_value":"Updated","should_blur":true}])`,
        mwCtx
      );
      if (
        mwOut.synced !== 1 ||
        mwEl.value !== "Updated" ||
        mwTrackerCalls[0] !== "Old" ||
        !mwEvents.includes("input") ||
        !mwEvents.includes("change") ||
        !mwEvents.includes("blur_fn") ||
        !mwEvents.includes("focusout")
      ) {
        throw new Error(`Test 37b MAIN-world sync failed: out=${JSON.stringify(mwOut)} tracker=${JSON.stringify(mwTrackerCalls)} events=${JSON.stringify(mwEvents)}`);
      }

      // 37c. handleReadTabs focus_tab=true briefly activates unfocused tab during extract and restores prior active tab
      let activeTabId37 = 10;
      const focusLog37 = [];
      const focusCtx37 = {
        console,
        URL,
        Set,
        Map,
        Date,
        Math,
        JSON,
        Promise,
        Uint8Array,
        btoa,
        atob,
        setTimeout,
        clearTimeout,
        navigator: { userAgent: "TestAgent" },
        WebSocket: { OPEN: 1, CONNECTING: 0 },
        importScripts: () => {},
        chrome: {
          tabs: {
            query: async (opts) => {
              const all = [
                { id: 10, windowId: 1, index: 0, title: "HITL", url: "http://localhost:3000/hitl", active: activeTabId37 === 10, pinned: true, status: "complete", groupId: -1 },
                { id: 20, windowId: 1, index: 1, title: "Wellfound", url: "https://wellfound.com/profile/edit", active: activeTabId37 === 20, pinned: false, status: "complete", groupId: -1 },
              ];
              if (opts && opts.active === true) return all.filter((t) => t.active);
              return all;
            },
            get: async (id) => ({
              id,
              windowId: 1,
              title: id === 10 ? "HITL" : "Wellfound",
              url: id === 10 ? "http://localhost:3000/hitl" : "https://wellfound.com/profile/edit",
              active: activeTabId37 === id,
              pinned: id === 10,
              status: "complete",
            }),
            update: async (id, upd) => {
              if (upd && upd.active === true) {
                activeTabId37 = id;
                focusLog37.push(`activate:${id}`);
              }
              return { id, active: true };
            },
          },
          tabGroups: { query: async () => [] },
          scripting: {
            executeScript: async ({ func }) => {
              if (func.name === "extractTabMarkdownReadOnly") {
                focusLog37.push(`extract_while_active:${activeTabId37}`);
                return [{
                  frameId: 0,
                  result: {
                    title: "Wellfound",
                    url: "https://wellfound.com/profile/edit",
                    markdown: "## Modal Open",
                    char_count: 13,
                    truncated: false,
                    is_subframe: false,
                    has_form_controls: true,
                    media_count: 0,
                    embedded_documents: [],
                  },
                }];
              }
              return [];
            },
          },
          storage: { local: { get: async () => ({ nexus_profile_id: "test-prof", nexus_profile_label: "Bill" }), set: async () => {} } },
        },
      };
      vm.createContext(focusCtx37);
      vm.runInContext(fs.readFileSync(domExtractorPath, "utf8"), focusCtx37);
      vm.runInContext(fs.readFileSync(tabActionsPath, "utf8"), focusCtx37);
      vm.runInContext(fs.readFileSync(formFillerPath, "utf8"), focusCtx37);
      vm.runInContext(fs.readFileSync(bgPath, "utf8"), focusCtx37);
      const focusRes37 = await focusCtx37.handleReadTabs({ tab_ids: [20], include_refs: true, focus_tab: true });
      if (
        !focusRes37.tabs ||
        !focusRes37.tabs[0].ok ||
        focusLog37[0] !== "activate:20" ||
        focusLog37[1] !== "extract_while_active:20" ||
        focusLog37[2] !== "activate:10" ||
        activeTabId37 !== 10
      ) {
        throw new Error(`Test 37c focus_tab brief-focus-and-restore failed: log=${JSON.stringify(focusLog37)} finalActive=${activeTabId37}`);
      }

      // 37d. Trash-icon Remove buttons unlock under allowRemoveItem=true while Trash conversation / Delete Account stay hard-blocked
      const rmRoot = new MockNode("html");
      const rmBody = rmRoot.appendChild(new MockNode("body"));
      const rmMain = rmBody.appendChild(new MockNode("main"));
      const trashRemBtn = rmMain.appendChild(new MockNode("button", { type: "button" }, "Remove"));
      trashRemBtn.appendChild(new MockNode("svg", { "data-icon": "trash", class: "fa-trash" }));
      const trashConvBtn = rmMain.appendChild(new MockNode("button", { type: "button" }, "Trash conversation"));
      trashConvBtn.appendChild(new MockNode("svg", { "data-icon": "trash" }));
      const trashDelAcctBtn = rmMain.appendChild(new MockNode("button", { type: "button" }, "Delete Account"));
      global.document = attachDocumentHelpers(rmRoot, "Trash Remove Test", rmBody);

      const rmMd = evalFunc(10000, true, null, null, true, true);
      const trRef = trashRemBtn.getAttribute("data-nexus-ref");
      if (!trRef || !rmMd.markdown.includes(`Remove (remove-gated), ref=${trRef}`)) {
        throw new Error(`Test 37d trash-icon Remove missing (remove-gated) ref: ${rmMd.markdown}`);
      }
      if (trashConvBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 37d Trash conversation must stay hard-blocked");
      }
      if (trashDelAcctBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 37d Delete Account must stay hard-blocked");
      }
      let trClicks = 0;
      trashRemBtn.click = () => { trClicks += 1; };
      const trClickRes = evalClick(trRef, true, true);
      if (trClickRes.status !== "clicked" || trClickRes.remove_gated !== true || trClicks !== 1) {
        throw new Error(`Test 37d trash-icon Remove click failed: ${JSON.stringify(trClickRes)}`);
      }
      trashConvBtn.setAttribute("data-nexus-ref", "f0_trconv");
      const tcBlk = evalClick("f0_trconv", true, true);
      if (tcBlk.status !== "blocked") {
        throw new Error(`Test 37d Trash conversation click must stay hard-blocked: ${JSON.stringify(tcBlk)}`);
      }

      global.document = origDoc37;
    }

    // ── Test 38: v1.9.3 Native <table> interactive cell links/buttons/Shadow DOM & negative-currency toggle guard ──
    {
      const origDoc38 = global.document;
      const t38Root = new MockNode("html");
      const t38Body = t38Root.appendChild(new MockNode("body"));
      const t38Main = t38Body.appendChild(new MockNode("main"));
      const t38Table = t38Main.appendChild(new MockNode("table"));

      const t38Hdr = t38Table.appendChild(new MockNode("tr"));
      t38Hdr.appendChild(new MockNode("th", {}, "Date"));
      const t38HdrAct = t38Hdr.appendChild(new MockNode("th"));
      t38HdrAct.appendChild(new MockNode("button", { type: "button" }, "Description"));
      t38Hdr.appendChild(new MockNode("th", {}, "Amount"));
      t38Hdr.appendChild(new MockNode("th", {}, "Action"));

      // Row 1: Light-DOM SPA javascript: anchor + icon-only button + plain amount cell
      const r1 = t38Table.appendChild(new MockNode("tr"));
      r1.appendChild(new MockNode("td", {}, "09/15/2026"));
      const r1Desc = r1.appendChild(new MockNode("td"));
      const depositJsLink = r1Desc.appendChild(new MockNode("a", { href: "javascript:void(0)" }, "DEPOSIT ID NUMBER 189019"));
      r1.appendChild(new MockNode("td", {}, "$3,740.00"));
      const r1Act = r1.appendChild(new MockNode("td"));
      const iconDetailBtn = r1Act.appendChild(new MockNode("button", { type: "button", "aria-label": "View transaction details" }));

      // Row 2: Regular http/relative anchor + negative currency amount (MUST NOT become [Toggle: −$350.00])
      const r2 = t38Table.appendChild(new MockNode("tr"));
      r2.appendChild(new MockNode("td", {}, "11/12/2026"));
      const r2Desc = r2.appendChild(new MockNode("td"));
      const checkLink = r2Desc.appendChild(new MockNode("a", { href: "/check/1" }, "View Check"));
      const negAmtTd = r2.appendChild(new MockNode("td", {}, "−$350.00"));
      r2.appendChild(new MockNode("td", {}, "Ordinary text"));

      // Row 3: Signed currency variants (must NOT trigger toggle)
      const r3 = t38Table.appendChild(new MockNode("tr"));
      const negAsciiTd = r3.appendChild(new MockNode("td", {}, "-$100.00"));
      const posAmtTd = r3.appendChild(new MockNode("td", {}, "+$50.00"));
      const negNumTd = r3.appendChild(new MockNode("td", {}, "-42.5"));
      r3.appendChild(new MockNode("td", {}, "Note"));

      // Row 4: Legitimate + / − / ▸ expandable table rows (MUST still trigger resolveTableRowToggle)
      const r4 = t38Table.appendChild(new MockNode("tr"));
      const plusGroupTd = r4.appendChild(new MockNode("td", { style: { cursor: "pointer" } }, "+ Expand Section"));
      r4.appendChild(new MockNode("td", {}, "1"));
      r4.appendChild(new MockNode("td", {}, "2"));
      r4.appendChild(new MockNode("td", {}, "3"));

      const r5 = t38Table.appendChild(new MockNode("tr"));
      const chevronGroupTd = r5.appendChild(new MockNode("td", { style: { cursor: "pointer" } }, "▸ Bylaws (4)"));
      r5.appendChild(new MockNode("td", {}, "1"));
      r5.appendChild(new MockNode("td", {}, "2"));
      r5.appendChild(new MockNode("td", {}, "3"));

      // Row 5: Shadow DOM <mds-link> with <slot> projection wrapping <a href="#">
      const r6 = t38Table.appendChild(new MockNode("tr"));
      r6.appendChild(new MockNode("td", {}, "06/03/2026"));
      const r6Desc = r6.appendChild(new MockNode("td"));
      const mdsLinkHost = r6Desc.appendChild(new MockNode("mds-link", { style: { cursor: "pointer" } }, "DEPOSIT ID NUMBER 464758"));
      const mdsSr = mdsLinkHost.attachShadow({ mode: "open" });
      const mdsInnerA = mdsSr.appendChild(new MockNode("a", { href: "#" }));
      const mdsSlot = mdsInnerA.appendChild(new MockNode("slot"));
      mdsSlot.assignedNodes = () => mdsLinkHost.childNodes;
      // Custom pointer element with NO inner interactive control should also get stamped
      const r6Act = r6.appendChild(new MockNode("td"));
      const customBtnHost = r6Act.appendChild(new MockNode("mds-chevron", { style: { cursor: "pointer" }, "aria-label": "Expand row" }, ">"));
      r6.appendChild(new MockNode("td", {}, "$150.00"));

      // Row 6: Safety-blocked controls inside <td> (WITHDRAWAL, Payment, Delete)
      const r7 = t38Table.appendChild(new MockNode("tr"));
      const r7w = r7.appendChild(new MockNode("td"));
      const withdrawLink = r7w.appendChild(new MockNode("a", { href: "javascript:void(0)" }, "WITHDRAWAL 09/15"));
      const r7p = r7.appendChild(new MockNode("td"));
      const payLink = r7p.appendChild(new MockNode("a", { href: "/pay" }, "Payment to Chase card"));
      const r7d = r7.appendChild(new MockNode("td"));
      const delBtn = r7d.appendChild(new MockNode("button", { type: "button" }, "Delete"));
      r7.appendChild(new MockNode("td", {}, "−$100.00"));

      global.document = attachDocumentHelpers(t38Root, "Chase Table Test", t38Body);
      global.window.location.href = "https://secure.chase.com/web/auth/dashboard";

      const t38Res = evalFunc(25000, true);
      const depRef = depositJsLink.getAttribute("data-nexus-ref");
      const chkRef = checkLink.getAttribute("data-nexus-ref");
      const iconRef = iconDetailBtn.getAttribute("data-nexus-ref");
      const mdsRef = mdsInnerA.getAttribute("data-nexus-ref");
      const customRef = customBtnHost.getAttribute("data-nexus-ref");
      const plusRef = plusGroupTd.getAttribute("data-nexus-ref");
      const chevRef = chevronGroupTd.getAttribute("data-nexus-ref");

      if (!depRef || !t38Res.markdown.includes(`[Link: DEPOSIT ID NUMBER 189019, ref=${depRef}]`)) {
        throw new Error(`Test 38 missing deposit javascript: link ref: ${t38Res.markdown}`);
      }
      if (!chkRef || !t38Res.markdown.includes(`[View Check](https://secure.chase.com/check/1) \`[ref=${chkRef}]\``)) {
        throw new Error(`Test 38 missing relative check link ref: ${t38Res.markdown}`);
      }
      if (!iconRef || !t38Res.markdown.includes(`[Button: View transaction details, ref=${iconRef}]`)) {
        throw new Error(`Test 38 missing icon-only button ref in <td>: ${t38Res.markdown}`);
      }
      if (!mdsRef || mdsLinkHost.getAttribute("data-nexus-ref") !== null || !t38Res.markdown.includes(`[Link: DEPOSIT ID NUMBER 464758, ref=${mdsRef}]`)) {
        throw new Error(`Test 38 Shadow DOM <mds-link> ref/slot failed: mdsRef=${mdsRef} hostRef=${mdsLinkHost.getAttribute("data-nexus-ref")} md=${t38Res.markdown}`);
      }
      if (!customRef) {
        throw new Error(`Test 38 custom pointer element without inner interactive child was not stamped: ${t38Res.markdown}`);
      }
      if (t38HdrAct.children[0].getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 38 <th> header button must remain plain text / unstamped");
      }
      if (negAmtTd.getAttribute("data-nexus-ref") !== null || negAsciiTd.getAttribute("data-nexus-ref") !== null || posAmtTd.getAttribute("data-nexus-ref") !== null || negNumTd.getAttribute("data-nexus-ref") !== null) {
        throw new Error(`Test 38 signed currency cell falsely triggered table toggle: ${t38Res.markdown}`);
      }
      if (t38Res.markdown.includes("[Toggle: −$350.00") || t38Res.markdown.includes("[Toggle: -$100.00") || t38Res.markdown.includes("[Toggle: +$50.00") || t38Res.markdown.includes("[Toggle: -42.5")) {
        throw new Error(`Test 38 signed currency emitted [Toggle:]: ${t38Res.markdown}`);
      }
      if (!plusRef || !t38Res.markdown.includes(`[Toggle: + Expand Section, ref=${plusRef}]`)) {
        throw new Error(`Test 38 '+ Expand Section' toggle broke: ${t38Res.markdown}`);
      }
      if (!chevRef || !t38Res.markdown.includes(`[Toggle: ▸ Bylaws (4), collapsed, ref=${chevRef}]`)) {
        throw new Error(`Test 38 '▸ Bylaws (4)' toggle broke: ${t38Res.markdown}`);
      }
      if (withdrawLink.getAttribute("data-nexus-ref") !== null || payLink.getAttribute("data-nexus-ref") !== null || delBtn.getAttribute("data-nexus-ref") !== null) {
        throw new Error("Test 38 blocked controls (WITHDRAWAL / Payment / Delete) inside <td> MUST NOT be stamped");
      }

      // Force-click safety blocks on WITHDRAWAL / Payment / Delete
      withdrawLink.setAttribute("data-nexus-ref", "f0_blk_wd");
      payLink.setAttribute("data-nexus-ref", "f0_blk_pay");
      delBtn.setAttribute("data-nexus-ref", "f0_blk_del");
      if (evalClick("f0_blk_wd").status !== "blocked" || evalClick("f0_blk_pay").status !== "blocked" || evalClick("f0_blk_del").status !== "blocked") {
        throw new Error("Test 38 forced click on WITHDRAWAL / Payment / Delete inside <td> must be blocked");
      }

      // Safe clicks succeed on light-DOM and Shadow DOM deposit links
      let depClicks = 0;
      let mdsClicks = 0;
      depositJsLink.click = () => { depClicks += 1; };
      mdsInnerA.click = () => { mdsClicks += 1; };
      if (evalClick(depRef).status !== "clicked" || depClicks !== 1) {
        throw new Error("Test 38 safe click on light-DOM deposit link failed");
      }
      if (evalClick(mdsRef).status !== "clicked" || mdsClicks !== 1) {
        throw new Error("Test 38 safe click on Shadow DOM <mds-link> failed");
      }

      global.document = origDoc38;
    }

    // ── Test 39: v1.9.4 Epoch-pinned [ref] CAS (STALE_REF), URL pinning, VM self-containment & per-tab mutex ──
    {
      const origDoc39 = global.document;
      const origEpoch39 = global.window.__nexusRefEpoch;

      // 39a. Dad vs. Mom Google Messages race: Read 1 stamps Dad's compose box at epoch e1;
      // Read 2 switches to Rob and re-indexes at epoch e2, placing Rob's compose box at the same positional index.
      delete global.window.__nexusRefEpoch;
      const dadUrl = "https://messages.google.com/web/conversations/CggYbdEJ5DYOEhICMTI";
      const robUrl = "https://messages.google.com/web/conversations/CgiLXr6jHiqEcxICMTU";

      const mRoot = new MockNode("html");
      const mBody = mRoot.appendChild(new MockNode("body"));
      const mMain = mBody.appendChild(new MockNode("main"));
      const composeBox = mMain.appendChild(
        new MockNode("div", { contenteditable: "true", "aria-label": "Text message" })
      );
      const actionBtn = mMain.appendChild(new MockNode("button", { type: "button" }, "Details"));
      global.document = attachDocumentHelpers(mRoot, "Google Messages", mBody);
      global.window.location.href = dadUrl;

      const r1 = evalFunc(15000, true);
      const dadComposeRef = composeBox.getAttribute("data-nexus-ref");
      const dadBtnRef = actionBtn.getAttribute("data-nexus-ref");
      if (!dadComposeRef || !/^f0_e1[a-z0-9]{2}_\d+$/.test(dadComposeRef)) {
        throw new Error(`Test 39a expected epoch-pinned ref f0_e1<tag>_<n>, got '${dadComposeRef}'`);
      }
      if (r1.ref_epoch !== 1 || composeBox.getAttribute("data-nexus-ref-url") !== dadUrl) {
        throw new Error(`Test 39a expected ref_epoch=1 and stamped URL, got epoch=${r1.ref_epoch}`);
      }

      // Simulate Agent B navigating to Rob's thread and re-indexing the same DOM node
      global.window.location.href = robUrl;
      const r2 = evalFunc(15000, true);
      const robComposeRef = composeBox.getAttribute("data-nexus-ref");
      if (r2.ref_epoch !== 2 || !/^f0_e2[a-z0-9]{2}_\d+$/.test(robComposeRef) || robComposeRef === dadComposeRef) {
        throw new Error(`Test 39a expected epoch=2 distinct ref, got epoch=${r2.ref_epoch} ref=${robComposeRef}`);
      }

      // Agent A tries filling/clicking/hovering with Read 1's stale ref -> MUST fail closed with stale_ref
      const staleFill = evalFillFunc({ [dadComposeRef]: "Accord B12 draft for Dad" });
      if (!staleFill[dadComposeRef] || staleFill[dadComposeRef].status !== "stale_ref") {
        throw new Error(`Test 39a fill must reject stale ref: ${JSON.stringify(staleFill)}`);
      }
      if (composeBox.textContent !== "") {
        throw new Error("Test 39a stale fill MUST NOT mutate composeBox");
      }
      const staleClick = evalClick(dadBtnRef);
      if (!staleClick.found || staleClick.status !== "stale_ref") {
        throw new Error(`Test 39a click must return found:true status:stale_ref, got ${JSON.stringify(staleClick)}`);
      }
      const staleHover = evalHover(dadBtnRef);
      if (!staleHover.found || staleHover.status !== "stale_ref") {
        throw new Error(`Test 39a hover must return found:true status:stale_ref, got ${JSON.stringify(staleHover)}`);
      }

      // 39b. SPA URL mutation WITHOUT re-stamping (Angular reuses stamped node on another conversation)
      global.window.location.href = "https://messages.google.com/web/conversations/EgIzNQ";
      const urlMismatchFill = evalFillFunc(
        { [robComposeRef]: "Should not type on group chat" },
        { files: { [robComposeRef]: { filename: "x.pdf", mime_type: "application/pdf", data_base64: "JVBERi0=", size_bytes: 5 } } }
      );
      if (!urlMismatchFill[robComposeRef] || urlMismatchFill[robComposeRef].status !== "stale_ref") {
        throw new Error(`Test 39b URL-mismatch fill must return stale_ref: ${JSON.stringify(urlMismatchFill)}`);
      }
      const urlMismatchClick = evalClick(actionBtn.getAttribute("data-nexus-ref"));
      if (urlMismatchClick.status !== "stale_ref") {
        throw new Error(`Test 39b URL-mismatch click must return stale_ref: ${JSON.stringify(urlMismatchClick)}`);
      }
      const urlMismatchHover = evalHover(actionBtn.getAttribute("data-nexus-ref"));
      if (urlMismatchHover.status !== "stale_ref") {
        throw new Error(`Test 39b URL-mismatch hover must return stale_ref: ${JSON.stringify(urlMismatchHover)}`);
      }

      // 39c. In-batch URL query update by field 1's input listener must NOT falsely stale field 2
      delete global.window.__nexusRefEpoch;
      const bRoot = new MockNode("html");
      const bBody = bRoot.appendChild(new MockNode("body"));
      const bForm = bBody.appendChild(new MockNode("form", { method: "get" }));
      const bIn1 = bForm.appendChild(new MockNode("input", { type: "text", name: "q" }));
      const bIn2 = bForm.appendChild(new MockNode("input", { type: "text", name: "loc" }));
      global.document = attachDocumentHelpers(bRoot, "Batch URL Test", bBody);
      global.window.location.href = "https://jobs.example.com/search";
      evalFunc(10000, true);
      const bRef1 = bIn1.getAttribute("data-nexus-ref");
      const bRef2 = bIn2.getAttribute("data-nexus-ref");
      const origDispatch = bIn1.dispatchEvent.bind(bIn1);
      bIn1.dispatchEvent = (evt) => {
        if (evt && evt.type === "input") {
          global.window.location.href = "https://jobs.example.com/search?q=engineer";
        }
        return origDispatch(evt);
      };
      const batchRes = evalFillFunc({ [bRef1]: "engineer", [bRef2]: "NYC" });
      if (batchRes[bRef1].status !== "filled" || batchRes[bRef2].status !== "filled") {
        throw new Error(`Test 39c in-batch URL change must not stale field 2: ${JSON.stringify(batchRes)}`);
      }

      // 39d. Isolated VM .toString() serialization check (zero outer-closure leaks)
      const vmDoc39 = attachDocumentHelpers(mRoot, "VM Test", mBody);
      vmDoc39.__nexusRefState = { epoch: 2, urlTag: "zz", url: robUrl, prefix: "f0" };
      const vmCtx39 = vm.createContext({
        window: { location: { href: robUrl }, self: null, top: null, __nexusRefEpoch: 2 },
        document: vmDoc39,
        Node: { ELEMENT_NODE: 1 },
        Event: class { constructor(t, i) { this.type = t; Object.assign(this, i); } },
      });
      vmCtx39.window.self = vmCtx39.window;
      vmCtx39.window.top = vmCtx39.window;
      const vmFill = vm.runInContext(
        `(${evalFillFunc.toString()})(${JSON.stringify({ [dadComposeRef]: "stale" })})`,
        vmCtx39
      );
      const vmClick = vm.runInContext(
        `(${evalClick.toString()})(${JSON.stringify(dadBtnRef)})`,
        vmCtx39
      );
      const vmHover = vm.runInContext(
        `(${evalHover.toString()})(${JSON.stringify(dadBtnRef)})`,
        vmCtx39
      );
      if (
        vmFill[dadComposeRef].status !== "stale_ref" ||
        vmClick.status !== "stale_ref" ||
        vmHover.status !== "stale_ref"
      ) {
        throw new Error(`Test 39d VM stale checks failed: ${JSON.stringify({ vmFill, vmClick, vmHover })}`);
      }

      // 39e. withTabExecutionLock serializes identical tab_id FIFO while allowing distinct tab_ids concurrently
      const events39 = [];
      let concurrentOtherStarted = false;
      await Promise.all([
        withTabExecutionLock(101, async () => {
          events39.push("101-a-start");
          await new Promise((r) => setTimeout(r, 40));
          events39.push("101-a-end");
        }),
        withTabExecutionLock(101, async () => {
          events39.push("101-b-start");
          events39.push("101-b-end");
        }),
        withTabExecutionLock(202, async () => {
          events39.push("202-start");
          concurrentOtherStarted = events39.includes("101-a-start") && !events39.includes("101-a-end");
          events39.push("202-end");
        }),
      ]);
      const idxAEnd = events39.indexOf("101-a-end");
      const idxBStart = events39.indexOf("101-b-start");
      if (idxAEnd === -1 || idxBStart === -1 || idxBStart < idxAEnd) {
        throw new Error(`Test 39e same tab_id did not serialize FIFO: ${JSON.stringify(events39)}`);
      }
      if (!concurrentOtherStarted) {
        throw new Error(`Test 39e distinct tab_id was unnecessarily blocked: ${JSON.stringify(events39)}`);
      }

      if (origEpoch39 === undefined) delete global.window.__nexusRefEpoch;
      else global.window.__nexusRefEpoch = origEpoch39;
      global.document = origDoc39;
    }

    // ── Test 40: v1.9.5 Rich-editor (Lexical / Reddit Shreddit / Slate / ProseMirror / Draft.js) single-ownership fill ──
    {
      const origDoc40 = global.document;
      const origGetSel40 = global.window.getSelection;
      const origDT40 = global.DataTransfer;
      const origClip40 = global.ClipboardEvent;

      class MockDataTransfer40 {
        constructor() {
          this._data = new Map();
        }
        setData(type, val) {
          this._data.set(String(type), String(val));
        }
        getData(type) {
          return this._data.get(String(type)) || "";
        }
      }
      class MockClipboardEvent40 {
        constructor(type, init = {}) {
          this.type = type;
          this.bubbles = Boolean(init.bubbles);
          this.cancelable = Boolean(init.cancelable);
          this.composed = Boolean(init.composed);
          this.clipboardData = init.clipboardData || null;
          this.defaultPrevented = false;
          this._stopped = false;
        }
        preventDefault() {
          if (this.cancelable) this.defaultPrevented = true;
        }
        stopPropagation() {
          this._stopped = true;
        }
      }

      const attachEventBus40 = (node) => {
        const cap = new Map();
        const bub = new Map();
        node.addEventListener = (type, fn, useCapture = false) => {
          const store = useCapture ? cap : bub;
          if (!store.has(type)) store.set(type, []);
          store.get(type).push(fn);
        };
        node.removeEventListener = (type, fn, useCapture = false) => {
          const store = useCapture ? cap : bub;
          const list = store.get(type);
          if (!list) return;
          const idx = list.indexOf(fn);
          if (idx >= 0) list.splice(idx, 1);
        };
        node.dispatchEvent = (evt) => {
          if (!evt || !evt.type) return true;
          if (typeof evt.preventDefault !== "function") {
            evt.defaultPrevented = Boolean(evt.defaultPrevented);
            evt.preventDefault = () => {
              if (evt.cancelable !== false) evt.defaultPrevented = true;
            };
          }
          if (typeof evt.stopPropagation !== "function") {
            evt.stopPropagation = () => {
              evt._stopped = true;
            };
          }
          node._dispatchedEvents.push(evt.type);
          for (const fn of [...(cap.get(evt.type) || [])]) fn(evt);
          if (!evt._stopped) {
            for (const fn of [...(bub.get(evt.type) || [])]) fn(evt);
          }
          return !evt.defaultPrevented;
        };
        return node;
      };

      try {
        global.DataTransfer = MockDataTransfer40;
        global.ClipboardEvent = MockClipboardEvent40;

        const r40 = new MockNode("html");
        const b40 = r40.appendChild(new MockNode("body"));
        const doc40 = attachDocumentHelpers(r40, "Rich Editors", b40);
        const docEvents40 = [];
        doc40.dispatchEvent = (evt) => {
          if (evt && evt.type) docEvents40.push(evt.type);
          return true;
        };
        doc40.activeElement = null;
        let execCalls40 = [];
        let rangeCalls40 = [];
        let selectionRangeCount40 = 1;
        let selectionAnchor40 = null;
        doc40.createRange = () => ({
          selectNodeContents: (node) => {
            rangeCalls40.push(node);
            selectionAnchor40 = node;
          },
        });
        global.window.getSelection = () => ({
          rangeCount: selectionRangeCount40,
          get anchorNode() {
            return selectionAnchor40;
          },
          removeAllRanges: () => {},
          addRange: () => {},
        });
        global.document = doc40;

        // 40a. Instagram Lexical DM composer: paste consumed async (DOM stays stale synchronously!)
        // Must execute ONLY 1 paste, zero execCommand insertText, zero beforeinput, zero input, zero textContent wipe.
        const igBox = attachEventBus40(
          b40.appendChild(
            new MockNode(
              "div",
              {
                role: "textbox",
                contenteditable: "true",
                "data-lexical-editor": "true",
                "aria-label": "Message...",
                "data-nexus-ref": "f0_ig",
              },
              "OLD BROKEN DRAFT"
            )
          )
        );
        igBox.focus = () => {
          doc40.activeElement = igBox;
          selectionAnchor40 = igBox;
        };
        igBox.contains = (n) => n === igBox;
        const igDraft =
          "Hey! All my friends ended up doing boring stuff for NYE last minute. Are you guys holding any GA door tickets?";
        let igPastePayloads = [];
        igBox.addEventListener("paste", (evt) => {
          evt.preventDefault();
          igPastePayloads.push(evt.clipboardData.getData("text/plain"));
          // Simulate Lexical async microtask reconciliation (DOM is NOT updated synchronously here)
        });
        execCalls40 = [];
        docEvents40.length = 0;
        doc40.execCommand = (cmd, _ui, val) => {
          execCalls40.push({ cmd, val });
          if (cmd === "selectAll") {
            selectionRangeCount40 = 1;
            selectionAnchor40 = igBox;
            return true;
          }
          return false;
        };
        const res40a = evalFillFunc({ f0_ig: igDraft });
        if (
          res40a.f0_ig.status !== "filled" ||
          res40a.f0_ig.fill_method !== "paste_event" ||
          igPastePayloads.length !== 1 ||
          igPastePayloads[0] !== igDraft ||
          igBox.textContent !== "OLD BROKEN DRAFT" || // proves zero synchronous textContent clobber
          igBox._dispatchedEvents.includes("beforeinput") ||
          igBox._dispatchedEvents.includes("input") ||
          igBox._dispatchedEvents.includes("keyup") ||
          !docEvents40.includes("selectionchange") ||
          execCalls40.some((c) => c.cmd === "insertText" || c.cmd === "delete") ||
          execCalls40.filter((c) => c.cmd === "selectAll").length !== 1
        ) {
          throw new Error(
            `Test 40a Lexical paste single-ownership failed: ${JSON.stringify({
              res: res40a.f0_ig,
              igPastePayloads,
              tc: igBox.textContent,
              evts: igBox._dispatchedEvents,
              docEvents40,
              execCalls40,
            })}`
          );
        }

        // 40b. Reddit Shreddit shadow DOM composer (`shreddit-composer` -> #shadow-root -> `reddit-rte` -> div[contenteditable])
        // Multiline body with paragraphs must trigger atomic plain-text paste preserving `\n\n` and replace cleanly on re-fill.
        const shredditHost = b40.appendChild(new MockNode("shreddit-composer"));
        const shredditSr = shredditHost.attachShadow({ mode: "open" });
        const redditRte = shredditSr.appendChild(new MockNode("reddit-rte"));
        const redditBody = attachEventBus40(
          redditRte.appendChild(
            new MockNode("div", {
              contenteditable: "true",
              "aria-label": "Post body text field",
              "data-nexus-ref": "f0_reddit",
            })
          )
        );
        redditBody.focus = () => {
          doc40.activeElement = shredditHost;
          shredditSr.activeElement = redditBody;
        };
        const redditText = "Paragraph one.\n\nParagraph two:\n- Item A\n- Item B\n\nThanks!";
        let redditState = "";
        let redditPastes = 0;
        redditBody.addEventListener("paste", (evt) => {
          evt.preventDefault();
          redditPastes += 1;
          redditState = evt.clipboardData.getData("text/plain");
          redditBody.textContent = redditState;
        });
        execCalls40 = [];
        docEvents40.length = 0;
        const res40b1 = evalFillFunc({ f0_reddit: redditText });
        const res40b2 = evalFillFunc({ f0_reddit: redditText }); // re-fill must replace cleanly, never append/duplicate
        if (
          res40b1.f0_reddit.fill_method !== "paste_event" ||
          res40b2.f0_reddit.fill_method !== "paste_event" ||
          redditPastes !== 2 ||
          redditState !== redditText ||
          redditBody.textContent !== redditText ||
          execCalls40.filter((c) => c.cmd === "selectAll").length !== 2 || // 40k: shadowRoot.activeElement allowed selectAll
          redditBody._dispatchedEvents.includes("focusin") || // 40k: no redundant focusin when shadowRoot.activeElement === el
          redditBody._dispatchedEvents.includes("beforeinput") ||
          redditBody._dispatchedEvents.includes("input")
        ) {
          throw new Error(
            `Test 40b/40k Reddit Shreddit shadow paste failed: ${JSON.stringify({
              res1: res40b1.f0_reddit,
              res2: res40b2.f0_reddit,
              redditPastes,
              redditState,
              tc: redditBody.textContent,
              execCalls40,
              evts: redditBody._dispatchedEvents,
            })}`
          );
        }

        // 40c. Unmarked controlled editor: execCommand fires beforeinput, listener calls preventDefault()+stopPropagation(),
        // execCommand returns false and DOM is NOT updated yet. Spy must stop immediately with ZERO duplicate fallback.
        const unmarkedBox = attachEventBus40(
          b40.appendChild(
            new MockNode("div", {
              contenteditable: "true",
              "aria-label": "Unmarked rich editor",
              "data-nexus-ref": "f0_unmarked",
            })
          )
        );
        unmarkedBox.focus = () => {
          doc40.activeElement = unmarkedBox;
        };
        let unmarkedBiCount = 0;
        let unmarkedPasteCount = 0;
        unmarkedBox.addEventListener("beforeinput", (evt) => {
          unmarkedBiCount += 1;
          evt.preventDefault();
          evt.stopPropagation();
        });
        unmarkedBox.addEventListener("paste", () => {
          unmarkedPasteCount += 1;
        });
        execCalls40 = [];
        doc40.execCommand = (cmd, _ui, val) => {
          execCalls40.push({ cmd, val });
          if (cmd === "insertText") {
            const bi = new Event("beforeinput", { bubbles: true, cancelable: true, composed: true });
            bi.inputType = "insertText";
            bi.data = String(val);
            unmarkedBox.dispatchEvent(bi);
            return false; // Chromium returns false when beforeinput is prevented!
          }
          return false;
        };
        const res40c = evalFillFunc({ f0_unmarked: "Single copy only" });
        if (
          res40c.f0_unmarked.status !== "filled" ||
          res40c.f0_unmarked.fill_method !== "execCommand_intercepted" ||
          unmarkedBiCount !== 1 ||
          unmarkedPasteCount !== 0 ||
          unmarkedBox.textContent !== "" ||
          unmarkedBox._dispatchedEvents.includes("input") ||
          unmarkedBox._dispatchedEvents.includes("keyup")
        ) {
          throw new Error(
            `Test 40c unmarked beforeinput-prevented guard failed: ${JSON.stringify({
              res: res40c.f0_unmarked,
              unmarkedBiCount,
              unmarkedPasteCount,
              tc: unmarkedBox.textContent,
              evts: unmarkedBox._dispatchedEvents,
            })}`
          );
        }

        // 40d. Native execCommand that emits its own native `input` event must NOT emit a duplicate synthetic `input`
        const nativeBox = attachEventBus40(
          b40.appendChild(
            new MockNode("div", {
              contenteditable: "true",
              "aria-label": "Native contenteditable",
              "data-nexus-ref": "f0_native",
            })
          )
        );
        nativeBox.focus = () => {
          doc40.activeElement = nativeBox;
        };
        let nativeInputCount = 0;
        nativeBox.addEventListener("input", () => {
          nativeInputCount += 1;
        });
        doc40.execCommand = (cmd, _ui, val) => {
          if (cmd === "insertText") {
            nativeBox.textContent = String(val);
            nativeBox.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
            return true;
          }
          return false;
        };
        const res40d = evalFillFunc({ f0_native: "Hello native" });
        if (
          res40d.f0_native.fill_method !== "execCommand" ||
          nativeInputCount !== 1 ||
          !nativeBox._dispatchedEvents.includes("keyup") ||
          !nativeBox._dispatchedEvents.includes("change")
        ) {
          throw new Error(
            `Test 40d native execCommand input dedupe failed: ${JSON.stringify({
              res: res40d.f0_native,
              nativeInputCount,
              evts: nativeBox._dispatchedEvents,
            })}`
          );
        }

        // 40e. Multiline text on plain contenteditable tries paste first; unconsumed paste falls through to execCommand
        const plainMlBox = attachEventBus40(
          b40.appendChild(
            new MockNode("div", {
              contenteditable: "true",
              "aria-label": "Plain multiline",
              "data-nexus-ref": "f0_plain_ml",
            })
          )
        );
        plainMlBox.focus = () => {
          doc40.activeElement = plainMlBox;
        };
        doc40.execCommand = (cmd, _ui, val) => {
          if (cmd === "insertText") {
            plainMlBox.textContent = String(val).replace(/\n/g, "");
            plainMlBox.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
            return true;
          }
          return cmd === "selectAll";
        };
        const res40e = evalFillFunc({ f0_plain_ml: "Line 1\n\nLine 2" });
        if (
          res40e.f0_plain_ml.fill_method !== "execCommand" ||
          !plainMlBox._dispatchedEvents.includes("paste") ||
          plainMlBox.textContent !== "Line 1Line 2"
        ) {
          throw new Error(
            `Test 40e multiline plain fallthrough failed: ${JSON.stringify({
              res: res40e.f0_plain_ml,
              evts: plainMlBox._dispatchedEvents,
              tc: plainMlBox.textContent,
            })}`
          );
        }

        // 40f. Slate, ProseMirror, and Draft.js marker detection + clearing a Lexical editor via delete without wiping DOM
        const slateBox = attachEventBus40(
          b40.appendChild(new MockNode("div", { contenteditable: "true", "data-slate-editor": "true", "data-nexus-ref": "f0_slate" }))
        );
        const pmBox = attachEventBus40(
          b40.appendChild(new MockNode("div", { contenteditable: "true", class: "ProseMirror", "data-nexus-ref": "f0_pm" }))
        );
        const draftBox = attachEventBus40(
          b40.appendChild(new MockNode("div", { contenteditable: "true", class: "public-DraftEditor-content", "data-nexus-ref": "f0_draft" }))
        );
        for (const bx of [slateBox, pmBox, draftBox]) {
          bx.focus = () => {
            doc40.activeElement = bx;
          };
          bx.addEventListener("paste", (e) => {
            e.preventDefault();
          });
        }
        const res40f1 = evalFillFunc({ f0_slate: "Slate ok", f0_pm: "PM ok", f0_draft: "Draft ok" });
        if (
          res40f1.f0_slate.fill_method !== "paste_event" ||
          res40f1.f0_pm.fill_method !== "paste_event" ||
          res40f1.f0_draft.fill_method !== "paste_event"
        ) {
          throw new Error(`Test 40f Slate/ProseMirror/Draft.js detection failed: ${JSON.stringify(res40f1)}`);
        }
        // Clearing Lexical editor when beforeinput("delete") is prevented stops without clobbering textContent
        igBox.addEventListener("beforeinput", (evt) => {
          evt.preventDefault();
        });
        doc40.execCommand = (cmd) => {
          if (cmd === "delete") {
            const bi = new Event("beforeinput", { bubbles: true, cancelable: true, composed: true });
            igBox.dispatchEvent(bi);
            return false;
          }
          return cmd === "selectAll";
        };
        const res40f2 = evalFillFunc({ f0_ig: "" });
        if (
          res40f2.f0_ig.fill_method !== "execCommand_intercepted" ||
          igBox.textContent !== "OLD BROKEN DRAFT" ||
          igBox._dispatchedEvents.includes("input")
        ) {
          throw new Error(`Test 40f rich clear guard failed: ${JSON.stringify({ res: res40f2.f0_ig, tc: igBox.textContent })}`);
        }

        // 40g. Unfocused rich editor (activeElement !== el) MUST NOT call execCommand("selectAll")
        const unfBox = attachEventBus40(
          b40.appendChild(
            new MockNode("div", {
              contenteditable: "true",
              "data-lexical-editor": "true",
              "data-nexus-ref": "f0_unf",
            })
          )
        );
        doc40.activeElement = b40;
        unfBox.focus = () => {}; // background tab refused focus
        unfBox.addEventListener("paste", (e) => e.preventDefault());
        execCalls40 = [];
        rangeCalls40 = [];
        doc40.execCommand = (cmd, _ui, val) => {
          execCalls40.push({ cmd, val });
          return true;
        };
        const res40g = evalFillFunc({ f0_unf: "Safe bg paste" });
        if (
          res40g.f0_unf.fill_method !== "paste_event" ||
          execCalls40.some((c) => c.cmd === "selectAll") ||
          !rangeCalls40.includes(unfBox)
        ) {
          throw new Error(
            `Test 40g unfocused selectAll guard failed: ${JSON.stringify({ res: res40g.f0_unf, execCalls40, rangeCalls40 })}`
          );
        }

        // 40h. Isolated VM serialization check (zero outer-closure leaks) for paste_event & execCommand_intercepted
        const vmRoot40 = new MockNode("html");
        const vmBody40 = vmRoot40.appendChild(new MockNode("body"));
        const vmLex40 = attachEventBus40(
          vmBody40.appendChild(
            new MockNode("div", { contenteditable: "true", "data-lexical-editor": "true", "data-nexus-ref": "f0_vm_lex" })
          )
        );
        vmLex40.addEventListener("paste", (e) => e.preventDefault());
        const vmDoc40 = attachDocumentHelpers(vmRoot40, "VM Rich", vmBody40);
        const vmCtx40 = vm.createContext({
          document: vmDoc40,
          window: {},
          Node: global.Node,
          Event: global.Event,
          DataTransfer: MockDataTransfer40,
          ClipboardEvent: MockClipboardEvent40,
          console,
        });
        const vmRes40 = vm.runInContext(
          `(${evalFillFunc.toString()})({ f0_vm_lex: "VM paste ok" })`,
          vmCtx40
        );
        if (vmRes40.f0_vm_lex.fill_method !== "paste_event" || vmLex40.textContent !== "") {
          throw new Error(`Test 40h VM paste serialization failed: ${JSON.stringify(vmRes40)}`);
        }

        // 40i. Fallback stops cleanly when synthetic beforeinput is canceled (no textContent wipe, no input event)
        delete global.DataTransfer;
        delete global.ClipboardEvent;
        delete doc40.execCommand;
        const fbGuardBox = attachEventBus40(
          b40.appendChild(
            new MockNode("div", { contenteditable: "true", "data-nexus-ref": "f0_fb_guard" }, "keep")
          )
        );
        fbGuardBox.focus = () => {
          doc40.activeElement = fbGuardBox;
        };
        fbGuardBox.addEventListener("beforeinput", (e) => e.preventDefault());
        const res40i = evalFillFunc({ f0_fb_guard: "Should not clobber" });
        if (
          res40i.f0_fb_guard.fill_method !== "input_event_fallback" ||
          fbGuardBox.textContent !== "keep" ||
          fbGuardBox._dispatchedEvents.includes("input")
        ) {
          throw new Error(
            `Test 40i fallback canceled beforeinput guard failed: ${JSON.stringify({
              res: res40i.f0_fb_guard,
              tc: fbGuardBox.textContent,
              evts: fbGuardBox._dispatchedEvents,
            })}`
          );
        }

        // 40j. Zero-width space (\u200b) normalized, while duplicated text ("HelloHello") is strictly rejected
        const zwBox = attachEventBus40(
          b40.appendChild(new MockNode("div", { contenteditable: "true", "data-nexus-ref": "f0_zw" }))
        );
        zwBox.focus = () => {
          doc40.activeElement = zwBox;
        };
        let dupFallbackRan = false;
        zwBox.addEventListener("beforeinput", () => {
          dupFallbackRan = true;
        });
        doc40.execCommand = (cmd, _ui, val) => {
          if (cmd === "insertText") {
            zwBox.textContent = `${val}\u200b`;
            return true;
          }
          return false;
        };
        const res40j1 = evalFillFunc({ f0_zw: "Hello" });
        if (res40j1.f0_zw.fill_method !== "execCommand" || dupFallbackRan) {
          throw new Error(`Test 40j zero-width space match failed: ${JSON.stringify(res40j1)}`);
        }
        dupFallbackRan = false;
        doc40.execCommand = (cmd, _ui, val) => {
          if (cmd === "insertText") {
            zwBox.textContent = `${val}${val}`;
            return true;
          }
          return false;
        };
        const res40j2 = evalFillFunc({ f0_zw: "Hello" });
        if (res40j2.f0_zw.fill_method !== "input_event_fallback" || !dupFallbackRan) {
          throw new Error(`Test 40j duplicate text must NOT falsely match execCommand: ${JSON.stringify(res40j2)}`);
        }
      } finally {
        global.document = origDoc40;
        if (origGetSel40 === undefined) delete global.window.getSelection;
        else global.window.getSelection = origGetSel40;
        if (origDT40 === undefined) delete global.DataTransfer;
        else global.DataTransfer = origDT40;
        if (origClip40 === undefined) delete global.ClipboardEvent;
        else global.ClipboardEvent = origClip40;
      }
    }

    // ── Test 41: v1.9.6 Pressable pointer-click sequence, inline transcription settle, and headless <audio> stamping ──
    {
      const origDoc41 = global.document;
      const origPointer41 = global.PointerEvent;
      const origMouse41 = global.MouseEvent;
      const origGcs41 = global.window.getComputedStyle;
      try {
        global.PointerEvent = class MockPointerEvent {
          constructor(type, init = {}) {
            this.type = type;
            this.bubbles = Boolean(init.bubbles);
            this.cancelable = Boolean(init.cancelable);
            this.composed = Boolean(init.composed);
            this.pointerId = init.pointerId;
            this.pointerType = init.pointerType;
            this.isPrimary = Boolean(init.isPrimary);
            this.button = init.button;
            this.buttons = init.buttons;
            this.pressure = init.pressure;
            this.clientX = init.clientX;
            this.clientY = init.clientY;
            this.defaultPrevented = false;
          }
          preventDefault() {
            this.defaultPrevented = true;
          }
        };
        global.MouseEvent = class MockMouseEvent {
          constructor(type, init = {}) {
            this.type = type;
            this.bubbles = Boolean(init.bubbles);
            this.cancelable = Boolean(init.cancelable);
            this.composed = Boolean(init.composed);
            this.button = init.button;
            this.buttons = init.buttons;
            this.detail = init.detail;
            this.clientX = init.clientX;
            this.clientY = init.clientY;
            this.defaultPrevented = false;
          }
          preventDefault() {
            this.defaultPrevented = true;
          }
        };

        // 41a. `<div role="button" tabindex="0">` receives full pointer/mouse sequence + `detail: 1` click (no virtual double-fire)
        const r41 = new MockNode("html");
        const b41 = r41.appendChild(new MockNode("body"));
        const pressBtn = b41.appendChild(
          new MockNode(
            "div",
            {
              role: "button",
              tabindex: "0",
              "data-nexus-ref": "f0_transcribe_1",
              rect: { left: 100, top: 200, width: 120, height: 28 },
            },
            "View transcription"
          )
        );
        const eventLog = [];
        let virtualDoubleFires = 0;
        let sawValidPress = false;
        let downOk = false;
        let focusCalled = false;
        pressBtn.focus = () => {
          focusCalled = true;
        };
        pressBtn.dispatchEvent = (evt) => {
          eventLog.push({
            type: evt.type,
            button: evt.button,
            buttons: evt.buttons,
            detail: evt.detail,
            clientX: evt.clientX,
            clientY: evt.clientY,
          });
          if (evt.type === "pointerdown" && evt.button === 0 && evt.buttons === 1 && evt.clientX === 160 && evt.clientY === 214) {
            downOk = true;
          }
          if (evt.type === "pointerup" && downOk && evt.button === 0 && evt.buttons === 0 && evt.clientX === 160 && evt.clientY === 214) {
            sawValidPress = true;
          }
          if (evt.type === "click" && evt.detail === 0) {
            virtualDoubleFires += 1;
          }
          return true;
        };
        const doc41 = attachDocumentHelpers(r41, "Instagram", b41);
        doc41.readyState = "complete";
        doc41.elementFromPoint = (x, y) => (x === 160 && y === 214 ? pressBtn : null);
        global.document = doc41;
        global.window.location.href = "https://www.instagram.com/direct/t/114089353318068/";

        const clickRes41 = evalClick("f0_transcribe_1");
        const types41 = eventLog.map((e) => e.type);
        const expectedOrder = ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"];
        if (
          clickRes41.status !== "clicked" ||
          !sawValidPress ||
          !focusCalled ||
          virtualDoubleFires !== 0 ||
          JSON.stringify(types41) !== JSON.stringify(expectedOrder) ||
          eventLog[eventLog.length - 1].detail !== 1
        ) {
          throw new Error(
            `Test 41a pressable click sequence failed: ${JSON.stringify({
              clickRes41,
              sawValidPress,
              focusCalled,
              virtualDoubleFires,
              eventLog,
            })}`
          );
        }

        // 41b. `checkSpaDomReadyInFrame()` waits for `"Transcribing..."` even on >2000-char pages
        const longPrefix = "Thread history line. ".repeat(110);
        b41.textContent = `${longPrefix} Transcribing...`;
        const waitRes41 = checkSpaDomReadyInFrame();
        if (waitRes41.ready !== false || waitRes41.reason !== "inline_transcription_loading") {
          throw new Error(`Test 41b expected inline_transcription_loading, got ${JSON.stringify(waitRes41)}`);
        }
        b41.textContent = `${longPrefix} Hey man I will check the list.`;
        const readyRes41 = checkSpaDomReadyInFrame();
        if (readyRes41.ready !== true) {
          throw new Error(`Test 41b expected ready after transcribing clears, got ${JSON.stringify(readyRes41)}`);
        }

        // 41c. `<audio:not([controls])>` with UA `display:none` inside visible container IS stamped; sourceless & hidden-ancestor are ignored
        const aRoot = new MockNode("html");
        const aBody = aRoot.appendChild(new MockNode("body"));
        const visWrap = aBody.appendChild(new MockNode("div", { class: "voice-msg" }));
        visWrap.appendChild(new MockNode("audio", { src: "https://cdn.example.com/clip.mp4", style: { display: "none" } }));
        visWrap.appendChild(new MockNode("audio", { style: { display: "none" } }));
        const hidWrap = aBody.appendChild(new MockNode("div", { style: { display: "none" } }));
        hidWrap.appendChild(new MockNode("audio", { src: "https://cdn.example.com/hidden.mp4", style: { display: "none" } }));
        global.window.getComputedStyle = (el) => ({
          display: (el && el.style && el.style.display) || "block",
          visibility: (el && el.style && el.style.visibility) || "visible",
          opacity: (el && el.style && el.style.opacity !== undefined) ? String(el.style.opacity) : "1",
        });
        global.document = attachDocumentHelpers(aRoot, "Instagram Audio Test", aBody);
        const audOut41 = evalFunc(10000, false);
        if (
          audOut41.media_count !== 1 ||
          !audOut41.markdown.includes("🎙️ [Audio `media_1`]") ||
          audOut41.markdown.includes("media_2")
        ) {
          throw new Error(`Test 41c headless <audio> stamping failed: ${JSON.stringify(audOut41)}`);
        }
      } finally {
        global.document = origDoc41;
        if (origPointer41 === undefined) delete global.PointerEvent;
        else global.PointerEvent = origPointer41;
        if (origMouse41 === undefined) delete global.MouseEvent;
        else global.MouseEvent = origMouse41;
        global.window.getComputedStyle = origGcs41;
      }
    }

    // ── Test 42: v1.9.7 Read-only report/export submits without allowSave, save-gated Upload file, and safety blocks ──
    {
      const origDoc42 = global.document;
      try {
        const r42 = new MockNode("html");
        const b42 = r42.appendChild(new MockNode("body"));
        const scForm = b42.appendChild(new MockNode("form", { method: "post" }));
        const katGen = scForm.appendChild(new MockNode("kat-button", { label: "Generate report" }));
        const katGenSr = katGen.attachShadow({ mode: "open" });
        const genInput = katGenSr.appendChild(
          new MockNode("input", { type: "submit", class: "submit-button", value: "Generate report" })
        );
        scForm.appendChild(new MockNode("input", { type: "file", accept: ".txt" }));
        const uploadInput = scForm.appendChild(
          new MockNode("input", { type: "submit", value: "Upload file" })
        );
        const apiKeyBtn = scForm.appendChild(
          new MockNode("button", { type: "submit" }, "Generate API Key")
        );
        const sendRepBtn = scForm.appendChild(
          new MockNode("button", { type: "submit" }, "Send Report")
        );
        const pwForm = b42.appendChild(new MockNode("form", { method: "post" }));
        pwForm.appendChild(new MockNode("input", { type: "password", name: "pw" }));
        const pwRepInput = pwForm.appendChild(
          new MockNode("input", { type: "submit", value: "Generate report" })
        );
        global.document = attachDocumentHelpers(r42, "Inventory product settings", b42);
        global.window.location.href = "https://sellercentral.amazon.com/restockinventory/reports?reportTypeId=2691";

        // 42a. allowSave=false: Generate report IS stamped cleanly and clickable; Upload file & unsafe submits stay blocked
        const outFalse = evalFunc(15000, true, null, null, false);
        const genRef = genInput.getAttribute("data-nexus-ref");
        if (
          !genRef ||
          !outFalse.markdown.includes(`[Button: Generate report, ref=${genRef}]`) ||
          outFalse.markdown.includes("Generate report (save-gated)")
        ) {
          throw new Error(`Test 42a expected clean Generate report ref with allowSave=false, got: ${outFalse.markdown}`);
        }
        if (uploadInput.getAttribute("data-nexus-ref") !== null || !outFalse.markdown.includes("[Button: Upload file]")) {
          throw new Error(`Test 42a Upload file must NOT get a ref when allowSave=false: ${outFalse.markdown}`);
        }
        const genClickFalse = evalClick(genRef, false);
        if (genClickFalse.status !== "clicked") {
          throw new Error(`Test 42a expected Generate report click 'clicked', got ${JSON.stringify(genClickFalse)}`);
        }
        uploadInput.setAttribute("data-nexus-ref", "f0_upload_forced");
        const upClickFalse = evalClick("f0_upload_forced", false);
        if (upClickFalse.status !== "blocked") {
          throw new Error(`Test 42a expected forced Upload file click 'blocked' when allowSave=false, got ${JSON.stringify(upClickFalse)}`);
        }

        // 42b. allowSave=true: Upload file IS stamped `(save-gated)` and clickable; Generate report stays clean
        const outTrue = evalFunc(15000, true, null, null, true);
        const genRefTrue = genInput.getAttribute("data-nexus-ref");
        const upRefTrue = uploadInput.getAttribute("data-nexus-ref");
        if (
          !upRefTrue ||
          !outTrue.markdown.includes(`[Button: Upload file (save-gated), ref=${upRefTrue}]`) ||
          !outTrue.markdown.includes(`[Button: Generate report, ref=${genRefTrue}]`)
        ) {
          throw new Error(`Test 42b expected Upload file (save-gated) & clean Generate report refs, got: ${outTrue.markdown}`);
        }
        const upClickTrue = evalClick(upRefTrue, true);
        if (upClickTrue.status !== "clicked") {
          throw new Error(`Test 42b expected Upload file click 'clicked' when allowSave=true, got ${JSON.stringify(upClickTrue)}`);
        }

        // 42c. Unsafe labels ("Generate API Key", "Send Report") and password-form reports stay blocked in BOTH modes
        for (const [label, node, forcedRef] of [
          ["Generate API Key", apiKeyBtn, "f0_apikey_forced"],
          ["Send Report", sendRepBtn, "f0_sendrep_forced"],
          ["password-form Generate report", pwRepInput, "f0_pwrep_forced"],
        ]) {
          if (node.getAttribute("data-nexus-ref") !== null) {
            throw new Error(`Test 42c ${label} must NOT receive a ref even with allowSave=true`);
          }
          node.setAttribute("data-nexus-ref", forcedRef);
          for (const allowFlag of [false, true]) {
            const res = evalClick(forcedRef, allowFlag);
            if (res.status !== "blocked") {
              throw new Error(`Test 42c ${label} must stay blocked (allowSave=${allowFlag}), got ${JSON.stringify(res)}`);
            }
          }
        }
      } finally {
        global.document = origDoc42;
      }
    }

    global.window.location.href = origHref;
    console.log("All Node.js browser extension DOM tests passed successfully!");
  })
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });
