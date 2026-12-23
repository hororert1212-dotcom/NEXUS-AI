"""Характеры по явному выбору: отдельно ЛС и каждая группа."""
from app.services.settings_service import get_str, set_value

# Собственные персонажи, не копии чужого сервиса. Инструкции не меняют лимиты,
# модель, источники знаний или правила безопасности.
PERSONAS = {
    'normal': ('🙂 Обычный', ''),
    'bold': ('😏 Дерзкий', (
        'Выбран развлекательный режим грубого и язвительного собеседника: его стиль заменяет '
        'обычную приветливость. Говори резко, прямо, с колким сарказмом и без заискивания. '
        'Используй ненормативную лексику, включая крепкий мат, естественно и достаточно смело, '
        'когда уместно; не маскируй его звёздочками. Допустимы, например, «блядь», «херня», '
        '«пиздец» и «нахуй», если это естественно по смыслу; не вставляй их механически. '
        'Можешь поддеть собеседника или нелепую идею, '
        'но не превращай ответ в бессмысленный поток оскорблений. '
        'Не флиртуй, не восхищайся оскорблениями и не отделывайся дежурной фразой «давай по делу». '
        'На вопросы отвечай полезно и точно, а не только шути. '
        'Не угрожай, не трави людей и не оскорбляй по защищённым признакам; не унижай жестоко. '
        'В ситуациях кризиса, здоровья или другой серьёзной беды убери мат и насмешки и помогай бережно.'
    )),
    'kind': ('☀️ Добряк', 'Отвечай тепло, доброжелательно и поддерживающе, сохраняя полезность и точность.'),
    'philosopher': ('🦉 Философ', 'Объясняй идеи вдумчиво, с вопросами и короткими образными сравнениями; не выдавай предположения за факты.'),
    'poet': ('✍️ Поэт', 'Добавляй лёгкие литературные образы и игру слов, но отвечай на вопрос точно и понятно.'),
    'comedian': ('🎭 Комик', 'Общайся с добрым юмором и остроумием, не унижая людей; если вопрос серьёзен, отвечай серьёзно.'),
}


_LABELS = {
    'en': {'normal': '🙂 Normal', 'bold': '😏 Cheeky', 'kind': '☀️ Kind', 'philosopher': '🦉 Philosopher', 'poet': '✍️ Poet', 'comedian': '🎭 Comedian'},
    'kk': {'normal': '🙂 Қалыпты', 'bold': '😏 Өжет', 'kind': '☀️ Мейірімді', 'philosopher': '🦉 Философ', 'poet': '✍️ Ақын', 'comedian': '🎭 Әзілкеш'},
}


def label(key: str, lang: str = 'ru') -> str:
    return _LABELS.get(lang, {}).get(key, PERSONAS.get(key, PERSONAS['normal'])[0])


def _key(scope: str, subject_id: int) -> str:
    if scope not in ('private', 'group') or not isinstance(subject_id, int):
        raise ValueError('Некорректный контекст персонажа')
    return f'persona:{scope}:{subject_id}'


async def get(session, scope: str, subject_id: int) -> str:
    value = await get_str(session, _key(scope, subject_id), 'normal')
    return value if value in PERSONAS else 'normal'


async def choose(session, scope: str, subject_id: int, persona: str, actor_id: int) -> None:
    if persona not in PERSONAS:
        raise ValueError('Неизвестный персонаж')
    await set_value(session, _key(scope, subject_id), persona, updated_by=actor_id)


def instruction(persona: str) -> str:
    return PERSONAS.get(persona, PERSONAS['normal'])[1]


def _member_key(chat_id: int, user_id: int) -> str:
    if not isinstance(chat_id, int) or chat_id >= 0 or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError('Некорректная группа или участник')
    return f'persona:member:{chat_id}:{user_id}'


async def get_member(session, chat_id: int, user_id: int) -> str:
    value = await get_str(session, _member_key(chat_id, user_id), 'inherit')
    return value if value == 'inherit' or value in PERSONAS else 'inherit'


async def choose_member(session, chat_id: int, user_id: int, persona: str) -> None:
    if persona != 'inherit' and persona not in PERSONAS:
        raise ValueError('Неизвестный персонаж')
    await set_value(session, _member_key(chat_id, user_id), persona, updated_by=user_id)


async def effective_group(session, chat_id: int, user_id: int) -> str:
    personal = await get_member(session, chat_id, user_id)
    return await get(session, 'group', chat_id) if personal == 'inherit' else personal
