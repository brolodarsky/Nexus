const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');
const { marked } = require('marked');

// ---------------------------------------------------------------------------
// Directory Paths & Discovery
// ---------------------------------------------------------------------------
const PORTFOLIO_DIR = path.resolve(__dirname, '../../../../Vault/3. Operations/3.1. Career Strategy & Revenue/3.1.3. Professional Portfolio & Evidence');
const RESUMES_DIR = path.join(PORTFOLIO_DIR, 'Resumes');
const COVER_LETTERS_DIR = path.join(PORTFOLIO_DIR, 'Cover Letters');

function scanDir(dir) {
    const files = [];
    if (!fs.existsSync(dir)) return files;
    for (const entry of fs.readdirSync(dir)) {
        if (entry.endsWith('.md')) {
            files.push(path.join(dir, entry));
        }
    }
    return files;
}

function findRenderableFiles() {
    return [
        ...scanDir(RESUMES_DIR),
        ...scanDir(COVER_LETTERS_DIR),
    ].sort();
}

// ---------------------------------------------------------------------------
// Page Budget & Geometry Constants
// Standard Letter size at 96 DPI: 8.5" x 11" = 816px x 1056px
// CSS @page margin: 0.45in top/bottom (~43px each), 0.5in left/right (48px each)
// Usable content width: 816 - (2 * 48) = 720px
// Usable content height per Letter page: 1056 - (2 * 43) = 970px
// ---------------------------------------------------------------------------
const PAGE_HEIGHT_PX = 970;
const PAGE_MARGIN_X_PX = 48;
const PAGE_MARGIN_Y_PX = 43;
const APPROX_BULLET_HEIGHT_PX = 46;

// ---------------------------------------------------------------------------
// Frontmatter Output Filename Resolution
// Mirrors Python `service.resolve_output_stem()` without extra npm deps.
// ---------------------------------------------------------------------------
function resolveOutputStem(mdPath, markdownContent) {
    const fallback = path.basename(mdPath, '.md');
    const text = (markdownContent || '').replace(/^\uFEFF/, '');
    const fmMatch = text.match(/^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/);
    if (!fmMatch) return fallback;

    const fieldMatch = fmMatch[1].match(/^\s*output_filename\s*:\s*(.+?)\s*$/m);
    if (!fieldMatch) return fallback;

    let raw = fieldMatch[1].trim();
    // Unwrap matching YAML quotes ('...' or "..."), or strip unquoted inline # comments
    if ((raw.startsWith('"') && raw.endsWith('"')) || (raw.startsWith("'") && raw.endsWith("'"))) {
        raw = raw.slice(1, -1).trim();
    } else {
        raw = raw.replace(/\s+#.*$/, '').trim();
    }

    // Strip accidental .pdf/.docx extension and enforce filename-only safety
    const candidate = raw.replace(/\.(?:pdf|docx)$/i, '').trim();
    if (
        !candidate ||
        candidate === '.' ||
        candidate === '..' ||
        candidate.includes('..') ||
        candidate.startsWith('.') ||
        candidate.endsWith('.') ||
        /[<>:"/\\|?*\x00-\x1f]/.test(candidate)
    ) {
        console.warn(`  Warning: Unsafe output_filename '${raw}' in ${path.basename(mdPath)}; falling back to '${fallback}'.`);
        return fallback;
    }

    return candidate;
}

// ---------------------------------------------------------------------------
// Heading Date Right-Alignment
// Matches a single year, month-year, season-year, or range ending in a year /
// Present / Current so only trailing date segments pin flush-right.
// ---------------------------------------------------------------------------
const DATE_SEGMENT_RE = /^(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+|(?:Spring|Summer|Fall|Autumn|Winter|Expected)\s+)?(?:19|20)\d{2}(?:\s*[–—-]\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+|(?:Spring|Summer|Fall|Autumn|Winter|Expected)\s+)?(?:(?:19|20)\d{2}|Present|Current))?$/i;

// Splits <h3>/<h4> lines on their last pipe outside HTML tags when the trailing
// segment is a date, wrapping both sides in flex-friendly <span> elements.
function alignHeadingDates(html) {
    return html.replace(/<(h[34])>([\s\S]*?)<\/\1>/g, (fullMatch, tag, innerHtml) => {
        const pipeIdx = innerHtml.lastIndexOf('|');
        if (pipeIdx === -1) return fullMatch;

        // Guard against splitting inside an HTML tag attribute (no unclosed '<' after pipeIdx)
        const afterPipe = innerHtml.slice(pipeIdx + 1);
        const lastOpen = afterPipe.indexOf('<');
        const lastClose = afterPipe.indexOf('>');
        if (lastClose !== -1 && (lastOpen === -1 || lastClose < lastOpen)) {
            return fullMatch;
        }

        const leftHtml = innerHtml.slice(0, pipeIdx).trim();
        const rightHtml = afterPipe.trim();
        // Strip inline HTML tags (e.g. <strong>...</strong>) before regex-testing the date text
        const plainRight = rightHtml.replace(/<[^>]+>/g, '').trim();
        if (!DATE_SEGMENT_RE.test(plainRight)) return fullMatch;

        return `<${tag} class="heading-split"><span class="heading-left">${leftHtml}</span><span class="heading-date">${rightHtml}</span></${tag}>`;
    });
}

// ---------------------------------------------------------------------------
// Render a single markdown file to PDF and return page geometry metrics
// ---------------------------------------------------------------------------
async function renderToPdf(mdPath, browser) {
    const cssPath = path.resolve(__dirname, 'style.css');
    const markdownContent = fs.readFileSync(mdPath, 'utf-8');
    // Resolve export filename before stripping YAML frontmatter; keep baseName for metrics_cache.json
    const baseName = path.basename(mdPath, '.md');
    const outputStem = resolveOutputStem(mdPath, markdownContent);

    // Remove optional BOM + YAML frontmatter
    const contentWithoutFrontmatter = markdownContent.replace(/^\uFEFF?---[\s\S]*?---\r?\n/, '');

    // Remove Obsidian navigation links ("Back to:" or "**Back to:**" / "**Related:**" lines)
    const contentClean = contentWithoutFrontmatter.replace(/^\*{0,2}(?:Back to|Related):\*{0,2}.*\r?\n?/m, '');

    const parentDir = path.dirname(mdPath);

    const outputPath = path.join(parentDir, `${outputStem}.pdf`);
    const downloadsPath = path.join(process.env.USERPROFILE || '', 'Downloads', `${outputStem}.pdf`);

    const htmlContent = alignHeadingDates(marked.parse(contentClean));

    const fullHtml = `
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            ${fs.readFileSync(cssPath, 'utf-8')}
        </style>
    </head>
    <body>
        <div class="container">
            ${htmlContent}
        </div>
    </body>
    </html>
    `;

    const page = await browser.newPage();

    // Set viewport width to usable print area (Letter width minus horizontal 0.5in margins)
    const usableWidth = 816 - (2 * PAGE_MARGIN_X_PX);
    await page.setViewportSize({ width: usableWidth, height: 1056 - (2 * PAGE_MARGIN_Y_PX) });

    await page.setContent(fullHtml, { waitUntil: 'networkidle' });

    // Measure actual rendered scrollHeight before writing PDF
    const contentHeight = await page.evaluate(() => document.body.scrollHeight);

    await page.pdf({
        path: outputPath,
        format: 'Letter',
        printBackground: true,
    });

    await page.close();

    // Calculate page geometry budget metrics
    const totalPages = Math.ceil(contentHeight / PAGE_HEIGHT_PX);
    const lastPageUsed = contentHeight - ((totalPages - 1) * PAGE_HEIGHT_PX);
    const lastPageFillPct = Math.round((lastPageUsed / PAGE_HEIGHT_PX) * 100);
    const roomRemainingPx = (totalPages * PAGE_HEIGHT_PX) - contentHeight;
    // 1 bullet point ≈ 46px at 0.81rem body text with 1.24 line-height + 0.22rem bottom margin
    const approxBulletsRemaining = Math.floor(roomRemainingPx / APPROX_BULLET_HEIGHT_PX);

    // Calibrated page-fill bands: <85% leaves noticeable bottom whitespace ('ROOM'),
    // while 85%-95% provides balanced single-page visual density ('GOOD FIT').
    let verdict;
    if (lastPageFillPct < 65) verdict = 'UNDERFILL';
    else if (lastPageFillPct <= 84) verdict = 'ROOM';
    else if (lastPageFillPct <= 95) verdict = 'GOOD FIT';
    else if (lastPageFillPct <= 100) verdict = 'TIGHT FIT';
    else verdict = 'OVERFLOW';

    const metrics = {
        file: baseName,
        pages: totalPages,
        contentHeightPx: contentHeight,
        pageHeightPx: PAGE_HEIGHT_PX,
        lastPageFillPct,
        roomRemainingPx,
        approxBulletsRemaining,
        verdict,
    };

    // Mirror copy to user's Downloads directory
    if (downloadsPath) {
        try {
            fs.copyFileSync(outputPath, downloadsPath);
            console.log(`  PDF: ${outputPath}`);
            console.log(`  Copy: ${downloadsPath}`);
        } catch (copyErr) {
            console.warn(`  Warning: Could not copy to Downloads: ${copyErr.message}`);
            console.log(`  PDF: ${outputPath}`);
        }
    }

    return metrics;
}

// ---------------------------------------------------------------------------
// Headless Compiler CLI Entrypoint
// ---------------------------------------------------------------------------
async function main() {
    // Parse arguments: filter flags and capture target file paths
    const args = process.argv.slice(2);
    const flags = new Set(args.filter(arg => arg.startsWith('--')).map(arg => arg.toLowerCase()));
    const fileArgs = args.filter(arg => !arg.startsWith('--'));

    let selected = [];

    if (flags.has('--all') || (fileArgs.length === 0 && !flags.has('--help'))) {
        // Default to batch compiling all portfolio documents when invoked without args
        selected = findRenderableFiles();
    } else if (fileArgs.length > 0) {
        for (const filePath of fileArgs) {
            const resolved = path.resolve(filePath);
            if (fs.existsSync(resolved)) {
                selected.push(resolved);
            } else {
                console.error(`  Warning: File not found: ${resolved}`);
            }
        }
    }

    if (!selected || selected.length === 0) {
        console.log('No renderable documents found.');
        process.exit(0);
    }

    console.log(`\n  Compiling ${selected.length} document(s) to PDF...\n`);

    const browser = await chromium.launch();
    const allMetrics = [];

    for (const file of selected) {
        const baseName = path.basename(file, '.md');
        console.log(`  --- ${baseName} ---`);
        const metrics = await renderToPdf(file, browser);
        allMetrics.push(metrics);
        console.log('');
    }

    await browser.close();

    // Summary table output
    if (allMetrics.length > 0) {
        console.log('  ' + '═'.repeat(60));
        console.log('  📐 PAGE METRICS');
        console.log('  ' + '═'.repeat(60));
        for (const m of allMetrics) {
            const icon = m.verdict === 'GOOD FIT' ? '✅' :
                         m.verdict === 'TIGHT FIT' ? '🎯' :
                         m.verdict === 'ROOM' ? '📝' :
                         m.verdict === 'UNDERFILL' ? '⚠️' : '🔴';
            console.log(`  ${icon} ${m.file}`);
            console.log(`     Pages: ${m.pages} | Last page fill: ${m.lastPageFillPct}% | Verdict: ${m.verdict}`);
            if (m.approxBulletsRemaining > 0) {
                console.log(`     Room: ~${m.approxBulletsRemaining} bullet points remaining (~${m.roomRemainingPx}px)`);
            } else if (m.lastPageFillPct > 100) {
                console.log(`     Over by ~${Math.abs(m.roomRemainingPx)}px — trim ~${Math.ceil(Math.abs(m.roomRemainingPx) / APPROX_BULLET_HEIGHT_PX)} bullet points`);
            }
        }
        console.log('  ' + '─'.repeat(60));

        // Machine-readable JSON output for Python service and API consumers
        console.log(`  [METRICS_JSON] ${JSON.stringify(allMetrics)}`);
    }
    console.log('');
    console.log('  Done.');
}

if (require.main === module) {
    main().catch(err => {
        console.error('Error:', err);
        process.exit(1);
    });
}

// Export pure helpers so pytest/Node can unit-test date splitting without launching Chromium
module.exports = { alignHeadingDates, resolveOutputStem };
