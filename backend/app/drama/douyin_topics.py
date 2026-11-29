"""Derive short topic searches locally and interpret Douyin's visible counts."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .publish_copy import script_text

MAX_TOPICS = 5
MAX_QUERIES = 12
HASHTAG = re.compile(r'(?<![a-zA-Z0-9_])[#＃]([\w·-]{1,30})(?![\w·-])')
TOPIC_LABEL = re.compile(r'[\w·-][\w ·-]{0,29}')
KEYWORDS = re.compile(r'^[ \t>*-]*(?:关键词|核心概念|主题标签|视觉手法|知识内核|题材|主题)'
                      r'\**[ \t]*[:：][ \t]*\**([^\r\n]+)$', re.M)
PROMOTION_TAGS = {'上热门', '我要上热门', '热点小助手', '抖音小助手', '流量密码', '热门', 'dou', 'douplus'}
# These searches describe recurring subjects or techniques in the library. Each
# rule needs evidence from the current episode or series before it contributes.
RELATED_TOPICS = (
    (r'铁路坝[·\s]*雨巷|透视错觉|强制透视|视觉错觉|远近错位|一点透视|消失点',
     ('透视错觉', '视觉错觉', '一点透视')),
    (r'vibe\s*知识大赏', ('vibecode', 'vibe知识大赏', 'VibeCoding')),
    (r'vibe[\s_-]*cod(?:e|ing)(?![A-Za-z])', ('vibecode', 'VibeCoding', 'AI编程')),
    (r'AI[\s_-]*编程|AI写代码', ('AI编程', 'AI写代码')),
    (r'街景还原|实景还原|铁路坝[·\s]*雨巷|城市复刻|街道重建|三维重建', ('街景还原', '场景重建', '3D建模')),
    (r'three\s*\.?\s*js(?![A-Za-z])', ('ThreeJS',)),
    (r'three\s*\.?\s*js(?![A-Za-z])|三维动画|3d动画|3d建模|三维建模', ('3D动画', '3D建模')),
    (r'宜昌|铁路坝', ('宜昌',)),
    (r'办公室|上班|职场|同事', ('职场日常', '办公室日常')),
    (r'程序员|程序开发|软件开发|写代码', ('程序员', '程序员日常')),
    (r'知识科普|知识讲解|科普动画', ('知识科普', '科普动画')),
)


def topic_key(name: str) -> str:
    normalized = unicodedata.normalize('NFKC', name).strip().lstrip('#').casefold()
    return re.sub(r'[\s_-]+', '', normalized)


def distinct_topics(values) -> list[str]:
    topics = {}
    for value in values:
        name = unicodedata.normalize('NFKC', str(value)).strip().lstrip('#').strip()
        key = topic_key(name)
        if key and TOPIC_LABEL.fullmatch(name):
            topics.setdefault(key, name)
    return list(topics.values())


def has_topic(text: str, name: str) -> bool:
    return bool(re.search(rf'(?<![a-zA-Z0-9_])#{re.escape(name)}(?![\w·-])', text))


def publication_text(description: str, tags: list[str]) -> tuple[str, list[str]]:
    """Move inline hashtags to the topic list so the five-topic limit is shared."""
    topics = distinct_topics([*HASHTAG.findall(description), *tags])
    body = '\n'.join(line.strip() for line in HASHTAG.sub('', description).splitlines()).strip()
    return body, topics


def candidates(root: Path, state: dict, description: str, tags: list[str]) -> list[str]:
    publishing = state.get('publishing') or {}
    collection = publishing.get('collection') or {}
    final_path = str((state.get('finalVideo') or {}).get('path') or '').replace('\\', '/')
    context = '\n'.join((root.name, str(collection.get('name') or ''), str(state.get('episodeTitle') or ''),
                         Path(final_path).stem, str(publishing.get('title') or ''), description))
    try:
        script = script_text(root, state)
    except (OSError, ValueError):
        script = ''
    terms = re.findall(r'《([^》]{2,24})》', context)
    for line in KEYWORDS.findall(script):
        terms.extend(part.strip(' `*') for part in re.split(r'[,，、;；|/]', line))
    evidence = context + '\n' + script
    related = [name for pattern, names in RELATED_TOPICS if re.search(pattern, evidence, re.I) for name in names]
    anchors = {topic_key(name) for name in distinct_topics([*terms, *related])}
    content_key = topic_key(evidence)
    existing = {topic_key(tag): tag for tag in tags}
    supported = [tag for key, tag in existing.items() if not anchors or key in content_key
                 or any(len(anchor) >= 2 and anchor in key for anchor in anchors)]
    return [name for name in distinct_topics([*related[:3], *terms, *related[3:9], *supported, *related[9:]])
            if topic_key(name) not in PROMOTION_TAGS][:MAX_QUERIES]


def count_value(label: str) -> float:
    text = unicodedata.normalize('NFKC', label).strip().replace(',', '')
    match = re.fullmatch(r'([0-9]{1,16}(?:\.[0-9]{1,4})?)\s*([万亿]?)\+?', text)
    if not match:
        return 0
    number, unit = match.groups()
    return float(number) * {'': 1, '万': 10_000, '亿': 100_000_000}[unit]
