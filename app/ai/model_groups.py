"""Группы каталога только для отображения: не включают новые функции API."""
from __future__ import annotations

import json
import re
from sqlalchemy import select
from app.ai.capabilities import capabilities_of
from app.database.models import Setting

GROUP_LABELS = {'all': 'Все', 'popular': 'Популярные · топ-20', 'chat': 'Текст', 'code': 'Код', 'image': 'Изображения'}
CODE_TAGS = {'code', 'coding', 'programming', 'programming and code', 'код', 'программирование', 'разработка'}


def catalog_groups(item):
    """Учитываем только явно опубликованные теги и входные модальности."""
    groups = {'chat'}
    tags = item.get('task_tags')
    if isinstance(tags, list) and any(isinstance(tag, str) and tag.strip().casefold() in CODE_TAGS for tag in tags):
        groups.add('code')
    architecture = item.get('architecture')
    if isinstance(architecture, dict):
        inputs = architecture.get('input_modalities')
        if isinstance(inputs, list) and 'image' in inputs:
            groups.add('image')
    return sorted(groups)


async def load_catalog_groups(session):
    rows = (await session.execute(select(Setting).where(Setting.key.like('polza_groups:%')))).scalars()
    result = {}
    for row in rows:
        suffix = row.key.removeprefix('polza_groups:')
        if not suffix.isdigit():
            continue
        try:
            groups = json.loads(row.value)
        except (ValueError, TypeError):
            continue
        if isinstance(groups, list):
            result[int(suffix)] = {value for value in groups if isinstance(value, str) and value in GROUP_LABELS}
    return result


def groups_for_model(model, metadata):
    caps = capabilities_of(model)
    result = set(metadata.get(model.id, set()))
    if 'text' in caps or model.category == 'text':
        result.add('chat')
    # Название — подсказка, а не проверка качества или возможностей модели.
    identity = f"{model.slug} {model.display_name}".casefold()
    if 'code' in caps or re.search(r'(?<![a-z])(?:code|coder|codex|codestral)(?![a-z])', identity):
        result.add('code')
    if 'vision' in caps:
        result.add('image')
    return result
