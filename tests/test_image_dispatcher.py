"""Реальная маршрутизация aiogram и БД SQLite с полностью подставным провайдером."""
import os
import subprocess
import sys
import textwrap


def test_image_buttons_dispatch_through_real_router(tmp_path):
    program = textwrap.dedent('''
        import asyncio
        from datetime import datetime, timezone
        from decimal import Decimal
        from aiogram.client.session.base import BaseSession
        from aiogram.types import CallbackQuery, Chat, Message, Update, User
        from sqlalchemy import select
        from app.config import get_settings
        from app.database.session import set_engine, init_db, create_session, dispose_db
        from app.database.seed import seed_database
        from app.database.models import User as DBUser, Provider, MediaBillingJob
        from app.main import create_app
        from app.services import polza_image

        class TelegramStub(BaseSession):
            def __init__(self):
                super().__init__()
                self.messages = []
                self.callbacks = []
                self.photos = []
                self.edits = []
                self.counter = 0
            async def close(self): pass
            async def stream_content(self, *args, **kwargs):
                if False: yield b''
            async def make_request(self, bot, method, timeout=None):
                action = method.__api_method__
                if action == 'answerCallbackQuery':
                    self.callbacks.append(method.text)
                    return True
                if action == 'getMe':
                    return User(id=bot.id, is_bot=True, first_name='Test', username='TestBot')
                if action in ('sendMessage', 'sendPhoto', 'editMessageText'):
                    self.counter += 1
                    text = method.caption if action == 'sendPhoto' else method.text
                    if action == 'sendPhoto': self.photos.append(method.photo)
                    if action == 'editMessageText': self.edits.append(text)
                    msg = Message(message_id=self.counter, date=datetime.now(timezone.utc),
                                  chat=Chat(id=int(method.chat_id), type='private'), text=text,
                                  reply_markup=getattr(method, 'reply_markup', None))
                    msg = msg.as_(bot)
                    self.messages.append(msg)
                    return msg
                raise RuntimeError('Unexpected Telegram method: ' + action)

        async def main():
            settings = get_settings()
            set_engine(settings.database_url)
            await init_db()
            async with create_session() as session:
                await seed_database(session, settings)
            bot, dp = create_app(settings)
            await bot.session.close()
            bot.session = TelegramStub()
            author = User(id=settings.owner_id, is_bot=False, first_name='Owner')
            msg = Message(message_id=100, date=datetime.now(timezone.utc), chat=Chat(id=author.id, type='private'), from_user=author, text='/start')
            await dp.feed_update(bot, Update(update_id=1, message=msg), settings=settings)
            async def press(update_id, data):
                previous = bot.session.messages[-1]
                query = CallbackQuery(id='menu-' + str(update_id), from_user=author, chat_instance='private', message=previous, data=data)
                await dp.feed_update(bot, Update(update_id=update_id, callback_query=query), settings=settings)
            await press(10, 'm:generate')
            await press(11, 'm:gen_photo')
            assert any(b.callback_data == 'ig:new' for row in bot.session.messages[-1].reply_markup.inline_keyboard for b in row)
            await press(12, 'ig:new')
            assert 'Отправьте описание' in bot.session.messages[-1].text
            msg = Message(message_id=101, date=datetime.now(timezone.utc), chat=Chat(id=author.id, type='private'), from_user=author, text='кот')
            await dp.feed_update(bot, Update(update_id=13, message=msg), settings=settings)
            first = bot.session.messages[-1]
            assert 'Выберите модель' in first.text
            async with create_session() as session:
                owner = await session.get(DBUser, author.id)
                owner.credits = Decimal('10000')
                provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
                provider.enabled = True
                provider.api_key = 'fake-key'
                provider.api_key_env = None
                provider.base_url = 'https://polza.ai/api/v1'
                await session.commit()
            requests = []
            async def fake_json(client, method, url, **kwargs):
                requests.append(method)
                if method == 'GET':
                    return {'id': polza_image.MODELS['flux'].slug, 'type': 'image', 'providers': [{'name': 'mie',
                        'pricing': {'currency': 'RUB', 'unitParam': 'max_images', 'tiers': [
                            {'conditions': [], 'cost_rub': '4.875'},
                            {'conditions': ['image_resolution=1K'], 'cost_rub': '1.2'},
                            {'conditions': ['image_resolution=2K'], 'cost_rub': '1.875'},
                            {'conditions': ['image_resolution=4K'], 'cost_rub': '4.875'}]}}]}
                return {'id': 'gen_123', 'status': 'completed', 'data': [{'url': 'https://storage.polza.ai/test.png'}],
                        'usage': {'cost_rub': '1.2'}}
            polza_image._json = fake_json
            model_data = first.reply_markup.inline_keyboard[0][0].callback_data
            model_cb = CallbackQuery(id='model', from_user=author, chat_instance='private', message=first, data=model_data)
            await dp.feed_update(bot, Update(update_id=2, callback_query=model_cb), settings=settings)
            confirm = bot.session.messages[-1]
            assert 'FLUX' in confirm.text, confirm.text
            button = confirm.reply_markup.inline_keyboard[0][0].callback_data
            click = CallbackQuery(id='confirm', from_user=author, chat_instance='private', message=confirm, data=button)
            await dp.feed_update(bot, Update(update_id=3, callback_query=click), settings=settings)
            print('REQUESTS:', requests)
            print('CALLBACKS:', bot.session.callbacks)
            print('MESSAGES:', [m.text for m in bot.session.messages])
            print('PHOTOS:', bot.session.photos)
            assert requests == ['GET', 'POST'], requests
            assert any('Резерв создан' in text for text in bot.session.edits), bot.session.edits
            assert any('Ответ Polza получен' in text for text in bot.session.edits), bot.session.edits
            assert bot.session.photos == ['https://storage.polza.ai/test.png']
            assert any('Списано' in m.text for m in bot.session.messages)
            async with create_session() as session:
                jobs = (await session.execute(select(MediaBillingJob))).scalars().all()
                assert len(jobs) == 1 and jobs[0].status == 'settled'
            await dp.feed_update(bot, Update(update_id=4, callback_query=click), settings=settings)
            assert requests == ['GET', 'POST']
            await dispose_db()
            await bot.session.close()
        asyncio.run(main())
    ''')
    env = dict(os.environ, DATABASE_URL=f'sqlite+aiosqlite:///{tmp_path}/routing.db',
               BOT_TOKEN='123456789:TESTTOKEN_FOR_TESTS_abcdefabcdef', OWNER_ID='42')
    result = subprocess.run([sys.executable, '-c', program], capture_output=True, text=True, env=env, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
