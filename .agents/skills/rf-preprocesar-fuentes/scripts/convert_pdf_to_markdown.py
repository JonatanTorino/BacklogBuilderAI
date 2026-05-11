#!/usr/bin/env python3
"""
convert_pdf_to_markdown.py
Converts .pdf to Markdown preserving:
  - Headings H1-H6 (inferred from font size relative to body text)
  - Bold, italic (from font flags)
  - Hyperlinks (from PDF link annotations)
  - Bullet and numbered lists (nested, marker detection)
  - Tables (via pdfplumber if available, skipped otherwise)
  - Inline images (extracted to {docname}_images/ folder)
  - Page breaks (as horizontal rules between pages)

Usage:
    python convert_pdf_to_markdown.py <path_to_pdf_or_directory>

Requirements:
    pip install pymupdf pdfplumber
"""

import os
import sys
import re
import traceback
from collections import Counter, defaultdict

try:
    import fitz  # pymupdf
except ImportError:
    print("Error: pymupdf not installed. Run: pip install pymupdf")
    sys.exit(1)

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

# ── Constants ────────────────────────────────────────────────────────────────

# Font flag bits (pymupdf): bit1 = italic, bit4 = bold
_FLAG_ITALIC = 2
_FLAG_BOLD   = 16

# Characters that signal a bullet list item
_BULLET_CHARS = frozenset('•◦▪▸▶○●·→➤➢')

# Numbered list prefix: "1. " or "1) "
_NUMBERED_RE = re.compile(r'^(\d+)[.)]\s+')

# Heading size ratios relative to body font size → heading level
_HEADING_RATIOS = [
    (1.8,  1),
    (1.5,  2),
    (1.3,  3),
    (1.15, 4),
    (1.05, 5),
]

# Pages with fewer than this count skip running-content detection
_MIN_PAGES_FOR_RUNNING_CONTENT = 3

# Top/bottom margin fraction for header/footer zone detection
_RUNNING_ZONE = 0.12

# A running-content line must appear on at least this fraction of pages
_RUNNING_THRESHOLD = 0.4


# ════════════════════════════════════════════════════════════════════════════
# Document-level analysis
# ════════════════════════════════════════════════════════════════════════════

def _collect_body_size(doc):
    """
    First pass: determine the body font size (most frequent, weighted by
    character count). Ignores spans with fewer than 3 non-whitespace chars
    to avoid single letters (bullets, decorators) from skewing the result.
    """
    counter = Counter()
    for page in doc:
        blocks = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']
        for block in blocks:
            if block.get('type') != 0:
                continue
            for line in block.get('lines', []):
                for span in line.get('spans', []):
                    text = span.get('text', '').strip()
                    if len(text) >= 3:
                        size = round(span['size'], 1)
                        counter[size] += len(text)
    return counter.most_common(1)[0][0] if counter else 11.0


def _detect_running_content(doc):
    """
    Identify headers and footers: text lines that appear in the top or bottom
    zone on most pages. Returns a set of stripped text strings to skip.
    """
    if doc.page_count < _MIN_PAGES_FOR_RUNNING_CONTENT:
        return set()

    line_page_count = Counter()

    for page in doc:
        h = page.rect.height
        blocks = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']
        seen_this_page = set()
        for block in blocks:
            if block.get('type') != 0:
                continue
            for line in block.get('lines', []):
                bbox     = line.get('bbox', (0, 0, 0, h))
                y_center = (bbox[1] + bbox[3]) / 2
                in_zone  = y_center < h * _RUNNING_ZONE or y_center > h * (1 - _RUNNING_ZONE)
                if not in_zone:
                    continue
                text = ''.join(s.get('text', '') for s in line.get('spans', [])).strip()
                if text and text not in seen_this_page:
                    line_page_count[text] += 1
                    seen_this_page.add(text)

    threshold = max(2, doc.page_count * _RUNNING_THRESHOLD)
    return {text for text, count in line_page_count.items() if count >= threshold}


def _heading_level(size, body_size):
    """Return heading level 1–6, or 0 if the size is not heading-like."""
    if body_size <= 0:
        return 0
    ratio = size / body_size
    for min_ratio, level in _HEADING_RATIOS:
        if ratio >= min_ratio:
            return level
    return 0


# ════════════════════════════════════════════════════════════════════════════
# Inline formatting
# ════════════════════════════════════════════════════════════════════════════

def _apply_fmt(text, bold, italic):
    """Wrap text in Markdown inline markers, keeping leading/trailing spaces outside."""
    if not text:
        return ''
    stripped = text.strip()
    if not stripped:
        return text
    leading  = text[:len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()):]
    if bold and italic:
        stripped = f'***{stripped}***'
    elif bold:
        stripped = f'**{stripped}**'
    elif italic:
        stripped = f'*{stripped}*'
    return leading + stripped + trailing


def _render_spans(spans):
    """
    Render a list of span dicts to a Markdown inline string.
    Each span dict: {'text', 'flags', 'uri' (optional)}.
    """
    result = ''
    for span in spans:
        text   = span.get('text', '')
        flags  = span.get('flags', 0)
        bold   = bool(flags & _FLAG_BOLD)
        italic = bool(flags & _FLAG_ITALIC)
        uri    = span.get('uri')
        if not text:
            continue
        formatted = _apply_fmt(text, bold, italic)
        if uri:
            result += f'[{formatted}]({uri})'
        else:
            result += formatted
    return result


# ════════════════════════════════════════════════════════════════════════════
# Hyperlink annotation matching
# ════════════════════════════════════════════════════════════════════════════

def _attach_links(page_links, spans):
    """
    Mutate spans in-place: set 'uri' on any span whose bbox overlaps a link rect.
    """
    for link in page_links:
        uri = link.get('uri', '')
        if not uri:
            continue
        lrect = fitz.Rect(link['from'])
        for span in spans:
            srect = fitz.Rect(span['bbox'])
            if srect.intersects(lrect):
                span['uri'] = uri


# ════════════════════════════════════════════════════════════════════════════
# Image extraction
# ════════════════════════════════════════════════════════════════════════════

def extract_images(doc, output_dir, doc_name):
    """
    Extract all unique images from the PDF into {doc_name}_images/.
    Returns:
        xref_to_path : dict { xref (int) -> relative markdown path (str) }
        img_dir      : relative directory name
    """
    rel_dir      = f'{doc_name}_images'
    images_dir   = os.path.join(output_dir, rel_dir)
    xref_to_path = {}
    seen_xrefs   = set()

    for page in doc:
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)
            try:
                base_image = doc.extract_image(xref)
                ext        = base_image['ext']
                blob       = base_image['image']
                filename   = f'img_{xref}.{ext}'
                os.makedirs(images_dir, exist_ok=True)
                with open(os.path.join(images_dir, filename), 'wb') as fh:
                    fh.write(blob)
                xref_to_path[xref] = f'{rel_dir}/{filename}'
            except Exception:
                pass

    return xref_to_path, rel_dir


def _image_positions_on_page(page, xref_to_path):
    """
    Return sorted list of (y_top, xref) for images that appear on this page
    and whose xref is in xref_to_path.
    Falls back to appending at y=0 if get_image_info is unavailable.
    """
    positions = []
    try:
        # xrefs=True available since pymupdf 1.22.0
        for info in page.get_image_info(xrefs=True):
            xref = info.get('xref', 0)
            if xref and xref in xref_to_path:
                bbox = info.get('bbox', (0, 0, 0, 0))
                positions.append((bbox[1], xref))
    except (AttributeError, TypeError):
        # Older pymupdf — place images at y=0 (top of page order)
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            if xref in xref_to_path:
                positions.append((0, xref))
    positions.sort(key=lambda t: t[0])
    return positions


# ════════════════════════════════════════════════════════════════════════════
# Table extraction via pdfplumber
# ════════════════════════════════════════════════════════════════════════════

def _table_md(rows):
    """Convert a list of row-lists (cell strings/None) to a Markdown table string."""
    if not rows:
        return ''

    def clean(cell):
        if cell is None:
            return ''
        return str(cell).replace('\n', ' ').replace('|', '\\|').strip()

    cleaned   = [[clean(c) for c in row] for row in rows]
    col_count = max(len(r) for r in cleaned)

    def pad(row):
        return row + [''] * (col_count - len(row))

    lines = [
        '| ' + ' | '.join(pad(cleaned[0])) + ' |',
        '| ' + ' | '.join(['---'] * col_count) + ' |',
    ]
    for row in cleaned[1:]:
        lines.append('| ' + ' | '.join(pad(row)) + ' |')
    return '\n'.join(lines)


def _extract_tables_for_doc(pdf_path):
    """
    Extract tables per page using pdfplumber.
    Returns: { page_num (0-based): [ (y_top, bbox_tuple, md_str), ... ] }
    Sorted by y_top within each page.
    """
    result = defaultdict(list)
    if not HAS_PDFPLUMBER:
        return result
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page_num, page in enumerate(pdf.pages):
                for table_obj in page.find_tables():
                    rows = table_obj.extract()
                    if rows:
                        md   = _table_md(rows)
                        bbox = table_obj.bbox  # (x0, top, x1, bottom)
                        result[page_num].append((bbox[1], bbox, md))
        for page_num in result:
            result[page_num].sort(key=lambda t: t[0])
    except Exception:
        pass
    return result


# ════════════════════════════════════════════════════════════════════════════
# List detection
# ════════════════════════════════════════════════════════════════════════════

def _detect_list_item(text):
    """
    Returns (is_list, is_ordered, level, content_after_marker).
    Level is 0-based, estimated from leading whitespace (2 spaces per level).
    """
    stripped       = text.lstrip()
    leading_spaces = len(text) - len(stripped)
    level          = leading_spaces // 2

    if stripped and stripped[0] in _BULLET_CHARS:
        return True, False, level, stripped[1:].lstrip()
    if stripped.startswith('- ') or stripped.startswith('* '):
        return True, False, level, stripped[2:]
    m = _NUMBERED_RE.match(stripped)
    if m:
        return True, True, level, stripped[m.end():]

    return False, False, 0, text


# ════════════════════════════════════════════════════════════════════════════
# Page → Markdown blocks
# ════════════════════════════════════════════════════════════════════════════

def _weighted_avg_size(spans):
    total_chars = sum(len(s['text']) for s in spans) or 1
    return sum(s['size'] * len(s['text']) for s in spans) / total_chars


def _page_to_blocks(page, body_size, page_links, page_tables, xref_to_path, running_content):
    """
    Convert a single fitz Page to a list of Markdown block strings.

    Paragraph joining: lines within the same text block that are regular body
    text are accumulated and joined with a space before being emitted. This
    correctly reconstructs multi-line paragraphs that PDFs store as sequences
    of visual lines.

    Events (text blocks, images, tables) are sorted by their top-y coordinate
    so the output follows document reading order.
    """

    # ── Table regions (used to skip overlapping text blocks) ─────────────────
    table_rects = [
        fitz.Rect(bbox[0], bbox[1], bbox[2], bbox[3])
        for _, bbox, _ in page_tables
    ]

    def _in_table(bbox_tuple):
        r = fitz.Rect(bbox_tuple)
        return any(r.intersects(tr) for tr in table_rects)

    # ── Build sorted event list ───────────────────────────────────────────────
    # event: ('text', y, block) | ('image', y, xref) | ('table', y, idx, md)
    events = []

    raw_blocks = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']
    for block in raw_blocks:
        if block.get('type') == 0:
            events.append(('text', block['bbox'][1], block))

    for y, xref in _image_positions_on_page(page, xref_to_path):
        events.append(('image', y, xref))

    for idx, (y_top, bbox, md) in enumerate(page_tables):
        events.append(('table', y_top, idx, md))

    events.sort(key=lambda e: e[1])

    # ── State ─────────────────────────────────────────────────────────────────
    result         = []
    list_counters  = {}
    in_list        = False
    emitted_tables = set()   # indices (int), not id() — safe against GC reuse
    emitted_images = set()   # xrefs

    # ── Process events ────────────────────────────────────────────────────────
    for event in events:
        kind = event[0]

        # ── Table ─────────────────────────────────────────────────────────────
        if kind == 'table':
            _, _, t_idx, table_md_str = event
            if t_idx in emitted_tables:
                continue
            emitted_tables.add(t_idx)
            if in_list:
                result.append('')
                in_list = False
            list_counters.clear()
            result.append('')
            result.append(table_md_str)
            result.append('')
            continue

        # ── Image ─────────────────────────────────────────────────────────────
        if kind == 'image':
            _, _, xref = event
            if xref in emitted_images:
                continue
            emitted_images.add(xref)
            rel_path = xref_to_path.get(xref)
            if rel_path:
                result.append('')
                result.append(f'![image]({rel_path})')
                result.append('')
            continue

        # ── Text block ────────────────────────────────────────────────────────
        _, _, block = event
        if _in_table(block['bbox']):
            continue

        # Lines within a text block are the visual lines of one paragraph.
        # Accumulate regular body lines and join them before emitting so the
        # output produces proper paragraphs instead of broken-up single lines.
        para_lines = []

        def _flush_para():
            nonlocal in_list
            if not para_lines:
                return
            if in_list:
                result.append('')
                in_list = False
            list_counters.clear()
            result.append(' '.join(para_lines))
            para_lines.clear()

        for raw_line in block.get('lines', []):
            spans = []
            for raw_span in raw_line.get('spans', []):
                text = raw_span.get('text', '')
                if not text:
                    continue
                spans.append({
                    'text':  text,
                    'size':  round(raw_span.get('size', 11.0), 1),
                    'flags': raw_span.get('flags', 0),
                    'bbox':  raw_span.get('bbox', (0, 0, 0, 0)),
                    'uri':   None,
                })

            if not spans:
                continue

            _attach_links(page_links, spans)

            line_text = ''.join(s['text'] for s in spans)
            stripped  = line_text.strip()

            # Skip known headers/footers
            if stripped in running_content:
                continue

            if not stripped:
                _flush_para()
                result.append('')
                continue

            avg_size   = _weighted_avg_size(spans)
            heading_lv = _heading_level(avg_size, body_size)

            # ── Heading ───────────────────────────────────────────────────────
            if heading_lv > 0:
                _flush_para()
                md_text = _render_spans(spans)
                if in_list:
                    result.append('')
                    in_list = False
                list_counters.clear()
                result.append('')
                result.append(f'{"#" * heading_lv} {md_text.strip()}')
                result.append('')
                continue

            # ── List item ─────────────────────────────────────────────────────
            is_list_item, is_ordered, level, _ = _detect_list_item(line_text)
            if is_list_item:
                _flush_para()
                md_full     = _render_spans(spans).strip()
                md_stripped = md_full.lstrip()
                if md_stripped and md_stripped[0] in _BULLET_CHARS:
                    md_content = md_stripped[1:].lstrip()
                elif md_stripped.startswith('- ') or md_stripped.startswith('* '):
                    md_content = md_stripped[2:]
                else:
                    m = _NUMBERED_RE.match(md_stripped)
                    md_content = md_stripped[m.end():] if m else md_stripped

                indent = '  ' * level
                if is_ordered:
                    key = ('ordered', level)
                    list_counters[key] = list_counters.get(key, 0) + 1
                    marker = f'{list_counters[key]}.'
                else:
                    marker = '-'
                    list_counters.pop(('ordered', level), None)

                result.append(f'{indent}{marker} {md_content}')
                in_list = True
                continue

            # ── Regular body line — accumulate into paragraph ─────────────────
            if in_list:
                # Transitioning out of a list — flush before accumulating
                result.append('')
                in_list = False
            list_counters.clear()
            md_text = _render_spans(spans)
            if md_text.strip():
                para_lines.append(md_text.strip())

        # End of block: emit any accumulated paragraph
        _flush_para()

    return result


# ════════════════════════════════════════════════════════════════════════════
# Main conversion
# ════════════════════════════════════════════════════════════════════════════

def convert_pdf_to_markdown(pdf_path):
    if not os.path.exists(pdf_path):
        print(f"Error: File not found at '{pdf_path}'")
        return None

    try:
        doc_name   = os.path.splitext(os.path.basename(pdf_path))[0]
        output_dir = os.path.dirname(os.path.abspath(pdf_path))

        doc = fitz.open(pdf_path)

        # ── Analysis passes ──────────────────────────────────────────────────
        body_size       = _collect_body_size(doc)
        running_content = _detect_running_content(doc)

        # ── Extract images once up-front ─────────────────────────────────────
        xref_to_path, img_dir = extract_images(doc, output_dir, doc_name)

        # ── Extract tables once up-front (pdfplumber) ────────────────────────
        tables_by_page = _extract_tables_for_doc(pdf_path)

        # ── Page-by-page conversion ──────────────────────────────────────────
        all_blocks = []

        for page_num, page in enumerate(doc):
            page_links  = page.get_links()
            page_tables = tables_by_page.get(page_num, [])

            if page_num > 0:
                all_blocks.extend(['', '---', ''])

            page_blocks = _page_to_blocks(
                page, body_size, page_links, page_tables,
                xref_to_path, running_content,
            )
            all_blocks.extend(page_blocks)

        doc.close()

        # ── Collapse consecutive blank lines (max 1) ─────────────────────────
        output_lines = []
        prev_blank   = False
        for block in all_blocks:
            for line in block.split('\n'):
                is_blank = not line.strip()
                if is_blank and prev_blank:
                    continue
                output_lines.append(line)
                prev_blank = is_blank

        content = '\n'.join(output_lines).strip()

        md_path = os.path.join(output_dir, f'{doc_name}.md')
        with open(md_path, 'w', encoding='utf-8') as fh:
            fh.write(content + '\n')

        print(f"Successfully converted '{pdf_path}' to '{md_path}'")
        if xref_to_path:
            print(f"  Images saved to '{os.path.join(output_dir, img_dir)}'")
        if running_content:
            print(f"  Skipped {len(running_content)} recurring header/footer line(s).")
        if not HAS_PDFPLUMBER:
            print("  Note: pdfplumber not installed — tables were skipped. "
                  "Run: pip install pdfplumber")
        return md_path

    except FileNotFoundError as e:
        print(f"File not found: {e}")
    except PermissionError as e:
        print(f"Permission error: {e}")
    except fitz.FileDataError as e:
        print(f"Invalid or corrupted PDF file: {e}")
    except Exception as e:
        print(f"An unexpected error occurred while processing {pdf_path}: {e}")
        traceback.print_exc()
    return None


# ════════════════════════════════════════════════════════════════════════════
# Directory mode
# ════════════════════════════════════════════════════════════════════════════

def process_directory(directory_path):
    if not os.path.isdir(directory_path):
        print(f"Error: Directory not found at '{directory_path}'")
        return
    print(f"Processing all .pdf files in '{directory_path}'...")
    converted = []
    for filename in os.listdir(directory_path):
        if filename.lower().endswith('.pdf'):
            result = convert_pdf_to_markdown(os.path.join(directory_path, filename))
            if result:
                converted.append(result)
    print('Processing complete.')
    if converted:
        print('\nConverted files:')
        for f in converted:
            print(f"  '{f}'")


# ════════════════════════════════════════════════════════════════════════════
# Entry point
# ════════════════════════════════════════════════════════════════════════════

if __name__ == '__main__':
    if len(sys.argv) != 2:
        print('Usage: python convert_pdf_to_markdown.py <path_to_pdf_or_directory>')
        sys.exit(1)

    path = sys.argv[1]
    if os.path.isdir(path):
        process_directory(path)
    elif os.path.isfile(path):
        if path.lower().endswith('.pdf'):
            convert_pdf_to_markdown(path)
        else:
            print('Error: The specified file is not a .pdf file.')
            sys.exit(1)
    else:
        print(f"Error: '{path}' is not a valid file or directory.")
        sys.exit(1)
