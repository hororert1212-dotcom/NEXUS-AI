"""Проверка маршрутизации реального aiogram в отдельном процессе без сети."""
import os
import subprocess
import sys
import textwrap


def test_private_start_group_chat_and_duel_router(tmp_path):
    program = textwrap.dedent('''
        import asyncio
        from datetime import datetime, timezone
        from decimal import Decimal
        from types import SimpleNamespace
        from aiogram.client.session.base import BaseSession
        from aiogram.types import CallbackQuery, Chat, Message, Update, User
        from sqlalchemy import select
        from app.config import get_settings
        from app.database.session import set_engine, init_db, create_session, dispose_db
        from app.database.seed import seed_database
        from app.database.models import GroupAccountLink, RequestStat, User as DBUser
        from app.ai import registry
        from app.ai.providers.base import ChatResult, Usage
        from app.main import create_app

        class TelegramStub(BaseSession):
            def __init__(self):
                super().__init__()
                self.sent = []
                self.messages = []
                self.counter = 100
            async def close(self):
                pass
            async def stream_content(self, *args, **kwargs):
                if False:
                    yield b''
            async def make_request(self, bot, method, timeout=None):
                action = method.__api_method__
                if action == 'getMe':
                    return User(id=bot.id, is_bot=True, first_name='Test', username='TestBot')
                if action in {'sendMessage', 'editMessageText'}:
                    self.counter += 1
                    self.sent.append(method.text)
                    chat_id = int(method.chat_id)
                    sent = Message(message_id=self.counter, date=datetime.now(timezone.utc),
                                   chat=Chat(id=chat_id, type='private' if chat_id > 0 else 'supergroup'),
                                   text=method.text, reply_markup=getattr(method, 'reply_markup', None))
                    self.messages.append(sent)
                    return sent
                if action in {'answerCallbackQuery', 'sendChatAction'}:
                    return True
                raise RuntimeError('Unexpected Telegram action: ' + action)

        class AIStub:
            def __init__(self):
                self.calls = []
            async def chat(self, model, messages, **kwargs):
                self.calls.append((model, messages))
                return ChatResult(text='Тестовый ответ', usage=Usage(tokens_in=20, tokens_out=10), latency_ms=10)

        async def main():
            settings = get_settings()
            set_engine(settings.database_url)
            await init_db()
            async with create_session() as session:
                await seed_database(session, settings)
            bot, dp = create_app(settings)
            await bot.session.close()
            bot.session = TelegramStub()
            fake = AIStub()
            registry.get_adapter = lambda *args: fake
            assert 'my_chat_member' in dp.resolve_used_update_types()
            author = User(id=settings.owner_id, is_bot=False, first_name='User')
            private = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=settings.owner_id, type='private'), from_user=author, text='/start')
            await dp.feed_update(bot, Update(update_id=1, message=private), settings=settings)
            private_menu = bot.session.messages[-1]
            group_prefs = CallbackQuery(id='prefs', from_user=author, chat_instance='private', message=private_menu, data='gp:home')
            await dp.feed_update(bot, Update(update_id=5, callback_query=group_prefs), settings=settings)
            assert any('Настройки для групп' in text for text in bot.session.sent)
            async with create_session() as session:
                assert await session.get(GroupAccountLink, settings.owner_id)
                owner = await session.get(DBUser, settings.owner_id)
                owner.credits = Decimal('1000')
                await session.commit()
            group = Message(message_id=2, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/ai@TestBot привет')
            await dp.feed_update(bot, Update(update_id=2, message=group), settings=settings)
            assert len(fake.calls) == 1
            assert 'Тестовый ответ' in bot.session.sent
            async with create_session() as session:
                stats = (await session.execute(select(RequestStat).where(RequestStat.kind == 'group_chat'))).scalars().all()
                assert len(stats) == 1 and stats[0].credits > 0
            duel = Message(message_id=3, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/duel@TestBot')
            await dp.feed_update(bot, Update(update_id=3, message=duel), settings=settings)
            assert any('Диалог двух ИИ' in text for text in bot.session.sent)
            menu = bot.session.messages[-1]
            data = menu.reply_markup.inline_keyboard[0][0].callback_data
            press = CallbackQuery(id='test-callback', from_user=author, chat_instance='test-chat', message=menu, data=data)
            await dp.feed_update(bot, Update(update_id=4, callback_query=press), settings=settings)
            assert any('Выберите модель' in text for text in bot.session.sent)
            await bot.session.close()
            await dispose_db()

        asyncio.run(main())
    ''')
    env = dict(os.environ)
    env.update(BOT_TOKEN='123456789:TESTTOKEN_FOR_TESTS_abcdefabcdef', OWNER_ID='42',
               OPENAI_API_KEY='test-placeholder', DATABASE_URL=f'sqlite+aiosqlite:///{tmp_path / "routing.db"}')
    result = subprocess.run([sys.executable, '-c', program], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
