"""纯图文剧本的识别与页解析。

图文剧本仍是本地 ``01_剧本`` 里的 Markdown，不引入第二种剧本格式。识别只在
以下任一条件成立时给出 ``kind='photo'``：显式的 ``作品类型：图文``、正文出现
``图文剧本``，或同时存在多页标题与 ``文案：`` 字段。解析结果只用于预填图文
作品，绝不改写原剧本。
"""
from __future__ import annotations

import re

PHOTO_TYPE = re.compile(r'^\s*(?:[-*>\s]*)(?:作品类型|内容形式|剧本类型|形式)\s*[:：]\s*(?:纯)?图文\s*$', re.M)
PHOTO_MARK = re.compile(r'图文剧本|图文作品|图文条漫|图文漫剧')
PAGE_HEADING = re.compile(
    r'^\s{0,3}(?:#{1,6}\s*)?(?:第\s*([0-9一二三四五六七八九十百零两]+)\s*页|图\s*([0-9]+)|P\s*([0-9]+))\s*'
    r'[:：、.．\-—]?\s*(.*?)\s*$', re.I)
TITLE = re.compile(r'^\s{0,3}#\s+(.+?)\s*$', re.M)
NAMED_TITLE = re.compile(r'^\s*(?:剧名|作品名|标题)\s*[:：]\s*(.+?)\s*$', re.M)
LABEL = re.compile(
    r'^\s*(?:[-*]\s*)?(文案|字幕|旁白|台词|画面|描述|场景|提示词|生图提示词|prompt)\s*[:：]\s*(.*?)\s*$', re.I)
TAG_LINE = re.compile(r'^\s*(?:标签|话题)\s*[:：]\s*(.+?)\s*$', re.M)
SEPARATOR = re.compile(r'^\s*[-*_]{3,}\s*$')
FRONTMATTER = re.compile(r'^\s*---\s*\n.*?\n\s*---\s*\n', re.S)
PAGE_NUMBER = re.compile(r'^[0-9一二三四五六七八九十百零两]+$')

CAPTION_LABELS = {'文案', '字幕', '旁白', '台词'}
VISUAL_LABELS = {'画面', '描述', '场景'}
PROMPT_LABELS = {'提示词', '生图提示词', 'prompt'}


def _section_heading(line: str):
    """Kept for callers that need to inspect one explicit page heading."""
    match = PAGE_HEADING.match(line)
    if match:
        return (match.group(4) or match.group(0).strip('# ').strip())
    return None


def _page_blocks(text: str) -> list[tuple[str, str]]:
    """Return ``(heading, body)`` blocks split by page headings or ``---``."""
    lines = text.splitlines()
    explicit = any(PAGE_HEADING.match(line) for line in lines)
    separated = any(SEPARATOR.match(line) for line in lines)
    use_sections = not explicit and not separated
    blocks: list[tuple[str, list[str]]] = []
    heading = ''
    body: list[str] = []
    found_heading = False
    for line in lines:
        title = None
        page = PAGE_HEADING.match(line)
        if page:
            title = (page.group(4) or page.group(0).strip('# ').strip())
            found_heading = True
        elif use_sections:
            section = re.match(r'^\s{0,3}(#{2,3})\s+(.+?)\s*$', line)
            if section:
                value = _strip_markup(section.group(2))
                if value and not PHOTO_MARK.search(value):
                    title = value
                    found_heading = True
        if title is not None:
            # Text before the first page heading is the script title/type area,
            # not a page. Drop it once real page headings exist.
            if heading or any(item.strip() for item in body):
                blocks.append((heading, body))
            heading = title
            body = []
            continue
        if separated and SEPARATOR.match(line):
            if heading or any(item.strip() for item in body):
                blocks.append((heading, body))
            heading, body = '', []
            continue
        body.append(line)
    if heading or any(item.strip() for item in body):
        blocks.append((heading, body))
    if found_heading and blocks and not blocks[0][0]:
        preamble = '\n'.join(blocks[0][1])
        if not any(LABEL.match(item) for item in preamble.splitlines()):
            blocks.pop(0)
    if not found_heading and len(blocks) <= 1:
        # No page markers at all: treat each non-empty paragraph as one page so a
        # short 图文剧本 still becomes an editable, ordered list.
        paragraphs = [block.strip() for block in re.split(r'\n\s*\n', text)
                      if block.strip() and not block.strip().startswith('#')]
        if len(paragraphs) > 1:
            return [('', paragraph) for paragraph in paragraphs]
    return [(title, '\n'.join(body)) for title, body in blocks]


def _strip_markup(line: str) -> str:
    value = line.strip()
    value = re.sub(r'^>\s*', '', value)
    value = re.sub(r'^[*\-+]\s*', '', value)
    value = re.sub(r'\*\*(.+?)\*\*', r'\1', value)
    value = re.sub(r'__(.+?)__', r'\1', value)
    return value.strip()


def parse_script(text: str) -> dict:
    """Parse a Markdown script into an ordered list of 图文 pages.

    The parser is deliberately lossless about what it could not classify: every
    page keeps its raw body in ``text`` while ``caption``/``visual``/``prompt``
    are best-effort projections. A video script can therefore still be edited as
    a 图文 work without pretending it was detected as one.
    """
    source = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    if source.startswith('\ufeff'):
        source = source[1:]
    source = FRONTMATTER.sub('', source, count=1)
    detected = bool(PHOTO_TYPE.search(source) or PHOTO_MARK.search(source[:2000]))
    headings = [match.group(4).strip() for match in
                (PAGE_HEADING.match(line) for line in source.splitlines()) if match]
    labelled = sum(1 for line in source.splitlines() if LABEL.match(line))
    section_count = sum(1 for line in source.splitlines()
                        if re.match(r'^\s{0,3}#{2,3}\s+\S', line))
    if not detected and len(headings) >= 2 and labelled >= 1:
        detected = True
    if not detected and section_count >= 2 and labelled >= 2:
        detected = True
    title = ''
    match = NAMED_TITLE.search(source)
    if match:
        title = _strip_markup(match.group(1))
    if not title:
        for line in source.splitlines():
            if PAGE_HEADING.match(line):
                continue
            heading = TITLE.match(line)
            if heading:
                candidate = _strip_markup(heading.group(1))
                if candidate and not PHOTO_MARK.fullmatch(candidate):
                    title = candidate
                    break
    tags: list[str] = []
    tag_match = TAG_LINE.search(source)
    if tag_match:
        tags = [item for item in re.split(r'[\s,，、#]+', tag_match.group(1)) if item][:10]
    pages = []
    for index, (heading, body) in enumerate(_page_blocks(source), start=1):
        captions, visuals, prompts, leftovers = [], [], [], []
        for line in body.splitlines():
            if not line.strip() or SEPARATOR.match(line):
                continue
            label = LABEL.match(line)
            if label:
                name, value = label.group(1), _strip_markup(label.group(2))
                if name.lower() == 'prompt' or name in PROMPT_LABELS:
                    if value:
                        prompts.append(value)
                elif name in CAPTION_LABELS:
                    if value:
                        captions.append(value)
                elif name in VISUAL_LABELS:
                    if value:
                        visuals.append(value)
                continue
            stripped = _strip_markup(line)
            if stripped:
                leftovers.append(stripped)
        caption = '\n'.join(captions) or '\n'.join(leftovers)
        visual = '\n'.join(visuals)
        prompt = '\n'.join(prompts) or visual
        pages.append({'index': index, 'heading': heading, 'caption': caption,
                      'visual': visual, 'prompt': prompt, 'text': body.strip()})
    return {'kind': 'photo' if detected else 'video', 'title': title,
            'tags': tags, 'pages': pages}


def is_photo_script(text: str) -> bool:
    return parse_script(text)['kind'] == 'photo'


def suggested_description(parsed: dict, limit: int = 1000) -> str:
    """Build a conservative default description from page captions."""
    parts = []
    for page in parsed.get('pages') or []:
        value = str(page.get('caption') or '').strip()
        if value and value not in parts:
            parts.append(value)
    text = '\n'.join(parts)
    return text[:limit].rstrip()
