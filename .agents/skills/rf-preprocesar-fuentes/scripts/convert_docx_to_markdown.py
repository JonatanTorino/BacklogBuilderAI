#!/usr/bin/env python3
"""
convert_docx_to_text_v2.py
Converts .docx to Markdown preserving:
  - Headings H1-H6 (including Title / Subtitle styles)
  - Bold, italic, underline (inline, combinable)
  - Hyperlinks
  - Bullet and numbered lists (nested, with real counter tracking)
  - Tables (Markdown table, merged cells deduplicated, pipes escaped)
  - Inline images (extracted to {docname}_images/ folder)
  - Line breaks and page breaks
  - Horizontal rules (paragraph border detection)

Usage:
    python convert_docx_to_text_v2.py <path_to_docx_or_directory>

Requirements:
    pip install python-docx
"""

import os
import sys
import traceback
import docx
import docx.text.paragraph
import docx.table
from docx.oxml.ns import qn

# ── Namespace helpers ────────────────────────────────────────────────────────

# DrawingML blip lives in a different namespace than w:
_A_BLIP  = '{http://schemas.openxmlformats.org/drawingml/2006/main}blip'
_R_EMBED = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed'

# ── Style name → heading level ───────────────────────────────────────────────

_HEADING_LEVEL = {
    'Title': 1, 'Subtitle': 2,
    'Heading 1': 1, 'Heading 2': 2, 'Heading 3': 3,
    'Heading 4': 4, 'Heading 5': 5, 'Heading 6': 6,
}

# ════════════════════════════════════════════════════════════════════════════
# Inline formatting
# ════════════════════════════════════════════════════════════════════════════

def _rpr_flag(rPr, tag):
    """True if a w:rPr boolean flag is present and not explicitly turned off."""
    el = rPr.find(tag)
    if el is None:
        return False
    val = el.get(qn('w:val'), '1')
    return val not in ('0', 'false', 'off')


def _run_fmt(r_elem):
    """Return (bold, italic, underline) for a w:r element."""
    rPr = r_elem.find(qn('w:rPr'))
    if rPr is None:
        return False, False, False
    bold      = _rpr_flag(rPr, qn('w:b'))
    italic    = _rpr_flag(rPr, qn('w:i'))
    u_el      = rPr.find(qn('w:u'))
    underline = u_el is not None and u_el.get(qn('w:val'), 'none') not in ('none', '0')
    return bold, italic, underline


def _apply_fmt(text, bold, italic, underline):
    """Wrap text in Markdown inline markers, keeping leading/trailing spaces outside."""
    if not text:
        return ''
    stripped = text.strip()
    if not stripped:
        return text  # only whitespace — return as-is
    leading  = text[:len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()):]
    if underline:
        stripped = f'<u>{stripped}</u>'
    if bold and italic:
        stripped = f'***{stripped}***'
    elif bold:
        stripped = f'**{stripped}**'
    elif italic:
        stripped = f'*{stripped}*'
    return leading + stripped + trailing


def _run_text(r_elem):
    """Extract the text string from a w:r element."""
    t = r_elem.find(qn('w:t'))
    return (t.text or '') if t is not None else ''


# ════════════════════════════════════════════════════════════════════════════
# Image extraction
# ════════════════════════════════════════════════════════════════════════════

def extract_images(doc, output_dir, doc_name):
    """
    Extract all images from the document part into {doc_name}_images/.
    Returns:
        image_rels  : dict { rId -> filename }
        rel_dir     : relative path string used in Markdown src, e.g. 'docname_images'
    """
    image_rels = {}
    rel_dir    = f'{doc_name}_images'
    images_dir = os.path.join(output_dir, rel_dir)

    for rId, rel in doc.part.rels.items():
        if 'image' not in rel.reltype.lower():
            continue
        try:
            part     = rel.target_part
            blob     = part.blob
            filename = os.path.basename(part.partname)
            os.makedirs(images_dir, exist_ok=True)
            with open(os.path.join(images_dir, filename), 'wb') as fh:
                fh.write(blob)
            image_rels[rId] = filename
        except Exception:
            pass  # external or broken image reference

    return image_rels, rel_dir


# ════════════════════════════════════════════════════════════════════════════
# Paragraph inline content → Markdown string
# ════════════════════════════════════════════════════════════════════════════

def _inline(p_elem, doc_part, image_rels, img_dir):
    """
    Convert a paragraph's inline content to Markdown.
    Three-pass approach: collect → merge adjacent same-format runs → render.
    Handles: runs, hyperlinks, inline images, line breaks.
    """
    # ── Pass 1: collect items in document order ────────────────────────────
    # Each item is a list so merging can mutate it.
    # Shapes: ['run', text, bold, italic, underline]
    #         ['image', rid]
    #         ['br', type_str]
    #         ['link', url_or_None, link_text_str]
    items = []

    for child in p_elem:
        tag = child.tag

        if tag == qn('w:r'):
            text = _run_text(child)
            bold, italic, underline = _run_fmt(child)
            if text:
                items.append(['run', text, bold, italic, underline])
            # Image inside run
            for blip in child.iter(_A_BLIP):
                rid = blip.get(_R_EMBED)
                if rid and rid in image_rels:
                    items.append(['image', rid])
            # Line break
            br = child.find(qn('w:br'))
            if br is not None:
                items.append(['br', br.get(qn('w:type'), '')])

        elif tag == qn('w:hyperlink'):
            rid = child.get(qn('r:id'))
            url = None
            if rid and rid in doc_part.rels:
                try:
                    url = doc_part.rels[rid].target_ref
                except Exception:
                    pass
            link_text = ''
            for r in child.findall(qn('w:r')):
                t = _run_text(r)
                if t:
                    b, i, u = _run_fmt(r)
                    link_text += _apply_fmt(t, b, i, u)
            items.append(['link', url, link_text])

        elif tag == qn('w:drawing'):
            for blip in child.iter(_A_BLIP):
                rid = blip.get(_R_EMBED)
                if rid and rid in image_rels:
                    items.append(['image', rid])

    # ── Pass 2: merge consecutive runs with identical formatting ───────────
    merged = []
    for item in items:
        if (item[0] == 'run' and merged and merged[-1][0] == 'run'
                and merged[-1][2:] == item[2:]):
            merged[-1][1] += item[1]  # concatenate text
        else:
            merged.append(item)

    # ── Pass 3: render to Markdown string ─────────────────────────────────
    result = ''
    for item in merged:
        kind = item[0]
        if kind == 'run':
            _, text, bold, italic, underline = item
            result += _apply_fmt(text, bold, italic, underline)
        elif kind == 'image':
            src = f'{img_dir}/{image_rels[item[1]]}'
            result += f'![image]({src})'
        elif kind == 'br':
            result += '\n\n---\n\n' if item[1] == 'page' else '  \n'
        elif kind == 'link':
            _, url, link_text = item
            if url and link_text:
                result += f'[{link_text}]({url})'
            else:
                result += link_text

    return result


# ════════════════════════════════════════════════════════════════════════════
# List detection
# ════════════════════════════════════════════════════════════════════════════

def _style_list_level(style_name):
    """'List Bullet 2' → 1, 'List Bullet' → 0 (0-based)."""
    parts = style_name.split()
    if parts and parts[-1].isdigit():
        return int(parts[-1]) - 1
    return 0


def _list_info(paragraph, doc):
    """
    Returns (is_list, level, is_ordered, num_id).
    level is 0-based.  num_id is the w:numId string (used as counter key).

    Detection order:
    1. w:numPr element (most reliable — handles custom styles)
    2. Style name fallback ('List Bullet', 'List Number', etc.)
    """
    style_name = paragraph.style.name if paragraph.style else ''

    # ── Try numPr first ────────────────────────────────────────────────────
    pPr = paragraph._p.pPr
    if pPr is not None:
        numPr = pPr.find(qn('w:numPr'))
        if numPr is not None:
            ilvl_el  = numPr.find(qn('w:ilvl'))
            numId_el = numPr.find(qn('w:numId'))
            if ilvl_el is not None and numId_el is not None:
                level  = int(ilvl_el.get(qn('w:val'), '0'))
                num_id = numId_el.get(qn('w:val'), '0')
                if num_id != '0':
                    is_ordered = False
                    try:
                        np = doc.part.numbering_part
                        if np:
                            abstract_id = None
                            for num in np._element.findall(qn('w:num')):
                                if num.get(qn('w:numId')) == num_id:
                                    a_el = num.find(qn('w:abstractNumId'))
                                    if a_el is not None:
                                        abstract_id = a_el.get(qn('w:val'))
                                    break
                            if abstract_id is not None:
                                for abs_num in np._element.findall(qn('w:abstractNum')):
                                    if abs_num.get(qn('w:abstractNumId')) == abstract_id:
                                        for lvl in abs_num.findall(qn('w:lvl')):
                                            if lvl.get(qn('w:ilvl')) == str(level):
                                                fmt_el = lvl.find(qn('w:numFmt'))
                                                if fmt_el is not None:
                                                    fmt = fmt_el.get(qn('w:val'), 'bullet')
                                                    is_ordered = fmt not in ('bullet', 'none', '')
                                                break
                                        break
                    except Exception:
                        is_ordered = 'Number' in style_name
                    return True, level, is_ordered, num_id

    # ── Fallback: style name ───────────────────────────────────────────────
    if 'List Bullet' in style_name:
        return True, _style_list_level(style_name), False, f'style_{style_name}'
    if 'List Number' in style_name:
        return True, _style_list_level(style_name), True, f'style_{style_name}'

    return False, 0, False, None


# ════════════════════════════════════════════════════════════════════════════
# Table → Markdown
# ════════════════════════════════════════════════════════════════════════════

def _table_md(table):
    """Convert a docx Table to a Markdown table string."""
    if not table.rows:
        return ''

    def unique_cells(row):
        """Deduplicate merged cells (python-docx repeats them by design)."""
        seen, result = [], []
        for cell in row.cells:
            if cell._tc not in seen:
                seen.append(cell._tc)
                result.append(cell)
        return result

    all_rows = []
    for row in table.rows:
        cells = unique_cells(row)
        all_rows.append([
            c.text.replace('\n', ' ').replace('|', '\\|').strip()
            for c in cells
        ])

    col_count = max(len(r) for r in all_rows)

    def pad(row):
        return row + [''] * (col_count - len(row))

    lines = []
    lines.append('| ' + ' | '.join(pad(all_rows[0])) + ' |')
    lines.append('| ' + ' | '.join(['---'] * col_count) + ' |')
    for row in all_rows[1:]:
        lines.append('| ' + ' | '.join(pad(row)) + ' |')

    return '\n'.join(lines)


# ════════════════════════════════════════════════════════════════════════════
# Horizontal rule detection
# ════════════════════════════════════════════════════════════════════════════

def _is_hr(paragraph):
    """True if the paragraph has a bottom border (common HR pattern in Word)."""
    pPr = paragraph._p.pPr
    if pPr is None:
        return False
    pBdr = pPr.find(qn('w:pBdr'))
    if pBdr is None:
        return False
    return pBdr.find(qn('w:bottom')) is not None


# ════════════════════════════════════════════════════════════════════════════
# Document body iteration (paragraphs + tables in order)
# ════════════════════════════════════════════════════════════════════════════

def _iter_body(doc):
    for child in doc.element.body:
        if child.tag == qn('w:p'):
            yield 'paragraph', docx.text.paragraph.Paragraph(child, doc)
        elif child.tag == qn('w:tbl'):
            yield 'table', docx.table.Table(child, doc)


# ════════════════════════════════════════════════════════════════════════════
# Main conversion
# ════════════════════════════════════════════════════════════════════════════

def convert_docx_to_markdown(docx_path):
    if not os.path.exists(docx_path):
        print(f"Error: File not found at '{docx_path}'")
        return None

    try:
        doc        = docx.Document(docx_path)
        doc_name   = os.path.splitext(os.path.basename(docx_path))[0]
        output_dir = os.path.dirname(os.path.abspath(docx_path))

        image_rels, img_dir = extract_images(doc, output_dir, doc_name)

        blocks = []

        # list_counters: { (num_id, level): int }  — tracks ordered list numbering
        list_counters  = {}
        # Track whether we are inside a list to insert blank lines around non-list blocks
        in_list        = False

        for kind, item in _iter_body(doc):

            # ── Table ──────────────────────────────────────────────────────
            if kind == 'table':
                if in_list:
                    blocks.append('')
                    in_list = False
                list_counters.clear()
                blocks.append(_table_md(item))
                blocks.append('')
                continue

            # ── Paragraph ─────────────────────────────────────────────────
            para       = item
            style_name = (para.style.name if para.style else '')

            # Horizontal rule
            if _is_hr(para):
                blocks.append('')
                blocks.append('---')
                blocks.append('')
                in_list = False
                list_counters.clear()
                continue

            # Heading
            heading_level = _HEADING_LEVEL.get(style_name)
            if heading_level:
                text = _inline(para._p, doc.part, image_rels, img_dir)
                if text.strip():
                    blocks.append('')   # blank before heading (collapsed if already blank)
                    blocks.append(f'{"#" * heading_level} {text}')
                    blocks.append('')   # blank after heading
                in_list = False
                list_counters.clear()
                continue

            # List item
            is_list, level, is_ordered, num_id = _list_info(para, doc)
            if is_list:
                text   = _inline(para._p, doc.part, image_rels, img_dir)
                indent = '  ' * level
                if is_ordered:
                    key = (num_id, level)
                    list_counters[key] = list_counters.get(key, 0) + 1
                    marker = f'{list_counters[key]}.'
                else:
                    marker = '-'
                blocks.append(f'{indent}{marker} {text}')
                in_list = True
                continue

            # Regular paragraph
            if in_list:
                blocks.append('')
                in_list = False
            list_counters.clear()

            text = _inline(para._p, doc.part, image_rels, img_dir)
            blocks.append(text if text.strip() else '')

        # ── Collapse consecutive blank lines (max 1) ───────────────────────
        # Split each block by \n first so embedded newlines (e.g. from page
        # breaks returned by _inline) are flattened into the line stream.
        output_lines = []
        prev_blank   = False
        for block in blocks:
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

        print(f"Successfully converted '{docx_path}' to '{md_path}'")
        if image_rels:
            print(f"  Images saved to '{os.path.join(output_dir, img_dir)}'")
        return md_path

    except FileNotFoundError as e:
        print(f"File not found: {e}")
    except PermissionError as e:
        print(f"Permission error: {e}")
    except docx.opc.exceptions.PackageNotFoundError as e:
        print(f"Invalid docx file: {e}")
    except Exception as e:
        print(f"An unexpected error occurred while processing {docx_path}: {e}")
        traceback.print_exc()
    return None


# ════════════════════════════════════════════════════════════════════════════
# Directory mode
# ════════════════════════════════════════════════════════════════════════════

def process_directory(directory_path):
    if not os.path.isdir(directory_path):
        print(f"Error: Directory not found at '{directory_path}'")
        return
    print(f"Processing all .docx files in '{directory_path}'...")
    converted = []
    for filename in os.listdir(directory_path):
        if filename.lower().endswith('.docx'):
            result = convert_docx_to_markdown(os.path.join(directory_path, filename))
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
        print('Usage: python convert_docx_to_text_v2.py <path_to_docx_or_directory>')
        sys.exit(1)

    path = sys.argv[1]
    if os.path.isdir(path):
        process_directory(path)
    elif os.path.isfile(path):
        if path.lower().endswith('.docx'):
            convert_docx_to_markdown(path)
        else:
            print('Error: The specified file is not a .docx file.')
            sys.exit(1)
    else:
        print(f"Error: '{path}' is not a valid file or directory.")
        sys.exit(1)
