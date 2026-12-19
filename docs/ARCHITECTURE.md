# Архитектура NEXUS AI

## Слои

```
Telegram (aiogram 3.26)
    │
    ▼
Middlewares: Auth (регистрация, роли, бан) → Throttle (анти-спам)
    │
    ▼
Handlers (user: start/chat/vision/documents/media/subscriptions/
          payments/support/profile/settings)
Admin (dashboard/users/subscriptions/finance/support/providers/
       limits/broadcast/audit/security/monitoring)
    │
    ▼
Services (бизнес-логика):
    limits — 5ч/суточные лимиты, атомарный резерв
    credits — NC, Decimal, резерв→списание→возврат
    subscriptions/payments — тарифы, Stars, идемпотентность
    chat_service — оркестрация AI-запроса
    support, budgets, queue, monitoring, scheduler, notifications
    │
    ▼
AI-слой:
    router  — выбор модели (AUTO/явный, тариф, кредиты, стоимость)
    registry — провайдеры, статусы «ключ есть» ≠ «проверено»
    providers/openai_compatible — OpenAI, DeepSeek, Gemini, Groq, …
    providers/anthropic         — нативный Messages API
    pricing/capabilities/history
    │
    ▼
Repositories → SQLAlchemy 2 async → SQLite (aiosqlite) / Alembic
```

## Ключевые решения

- **aiogram 3.26** закреплён: 3.34 падает на импорте под Python 3.11
  (`TypeError: unhashable type: 'FailFast'`).
- **Первый совпавший обработчик побеждает** — дубликаты фильтров убивают
  более поздние обработчики; в каждом роуте один обработчик на состояние,
  catch-all несут `StateFilter(None)`.
- **Колбэки** — строковые префиксы: `m:` меню, `p:` профиль, `s:` настройки,
  `c:` чат, `v:` фото, `doc:` документы, `t:` поддержка, `u:`/`a:` админка.
- **Атомарность лимитов** — `UPDATE … WHERE used < limit` в СУБД + повторы
  при `database is locked`; последний лимит достаётся ровно одному.
- **Резерв перед запросом** — лимит и кредиты резервируются до обращения
  к провайдеру и возвращаются при ошибке/таймауте/пустом ответе.
- **Decimal** во всей финансовой математике; курс `1000 NC = 0.01 USD`.
- **Секреты** — только в `.env`; `SecretRedactFilter` маскирует токены/ключи
  в логах; ключи в админке замаскированы.
- **Честные статусы** — недоступные модели/категории показывают реальную
  причину, без имитации прогресса и «бесплатных» обещаний.

## Тесты

`pytest` (asyncio auto): 52 кейса — регистрации/роли, лимиты (5ч,
перезапуск, гонка, возврат), кредиты, платежи (идемпотентность, разовый
TRIAL, валидация pre-checkout), подписки (168ч, статистика), поддержка
(анти-спам, эксклюзивный приём, оценка, переоткрытие), AI-чат на
фиктивных ответах API (история, недоступность, таймаут, кредиты,
отказ FREE), инфраструктура (сборка диспетчера, `alembic upgrade head`,
маскировка секретов, мониторинг, сидирование).
