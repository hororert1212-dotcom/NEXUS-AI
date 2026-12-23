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
        from aiogram.types import CallbackQuery, Chat, Message, Update, User, InlineKeyboardMarkup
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
                self.actions = []
                self.counter = 100
                self.deleted = []
                self.callback_answers = []
            async def close(self):
                pass
            async def stream_content(self, *args, **kwargs):
                if False:
                    yield b''
            async def make_request(self, bot, method, timeout=None):
                action = method.__api_method__
                self.actions.append(action)
                if action == 'getMe':
                    return User(id=bot.id, is_bot=True, first_name='Test', username='TestBot')
                if action in {'sendMessage', 'editMessageText'}:
                    self.counter += 1
                    self.sent.append(method.text)
                    chat_id = int(method.chat_id)
                    sent = Message(message_id=method.message_id if action == 'editMessageText' else self.counter, date=datetime.now(timezone.utc),
                                   chat=Chat(id=chat_id, type='private' if chat_id > 0 else 'supergroup'),
                                   from_user=User(id=bot.id, is_bot=True, first_name='Bot'), text=method.text, reply_markup=method.reply_markup if isinstance(getattr(method, 'reply_markup', None), InlineKeyboardMarkup) else None)
                    self.messages.append(sent)
                    return sent
                if action == 'deleteMessage':
                    self.deleted.append((int(method.chat_id), method.message_id))
                    return True
                if action == 'getChatMember':
                    return SimpleNamespace(status='member')
                if action in {'answerCallbackQuery', 'sendChatAction'}:
                    if action == 'answerCallbackQuery':
                        self.callback_answers.append(method.text)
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
            from app.database import seed
            from tests.legacy_seed_fixtures import PROVIDERS_SEED, MODELS_SEED
            from unittest.mock import patch
            async with create_session() as session:
                with patch.object(seed, "PROVIDERS_SEED", PROVIDERS_SEED), patch.object(seed, "MODELS_SEED", MODELS_SEED):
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
            # Меню персонажей и доступ к кнопкам через полный dispatcher.
            personal_open = CallbackQuery(id='persona-private', from_user=author, chat_instance='private', message=private_menu, data='p:home')
            await dp.feed_update(bot, Update(update_id=501, callback_query=personal_open), settings=settings)
            personal_menu = bot.session.messages[-1]
            pick_personal = CallbackQuery(id='persona-kind', from_user=author, chat_instance='private', message=personal_menu, data='p:set:kind')
            await dp.feed_update(bot, Update(update_id=502, callback_query=pick_personal), settings=settings)
            settings_cmd0 = Message(message_id=201, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/characters@TestBot')
            await dp.feed_update(bot, Update(update_id=503, message=settings_cmd0), settings=settings)
            persona_menu = bot.session.messages[-1]
            stranger0 = User(id=123456, is_bot=False, first_name='Stranger')
            denied = CallbackQuery(id='persona-denied', from_user=stranger0, chat_instance='group', message=persona_menu, data='g:persona:poet')
            await dp.feed_update(bot, Update(update_id=504, callback_query=denied), settings=settings)
            assert any('администратор' in (text or '') for text in bot.session.callback_answers)
            allowed = CallbackQuery(id='persona-allowed', from_user=author, chat_instance='group', message=persona_menu, data='g:persona:poet')
            await dp.feed_update(bot, Update(update_id=505, callback_query=allowed), settings=settings)
            from app.services import personas
            async with create_session() as session:
                assert await personas.get(session, 'private', author.id) == 'kind'
                assert await personas.get(session, 'group', -100123) == 'poet'
                assert await personas.get(session, 'group', -100124) == 'normal'
            group = Message(message_id=2, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/ai@TestBot привет')
            await dp.feed_update(bot, Update(update_id=2, message=group), settings=settings)
            assert len(fake.calls) == 1
            system_texts = [m.content for m in fake.calls[0][1] if m.role == 'system']
            assert any(personas.instruction('poet') in text for text in system_texts)
            assert not any(personas.instruction('kind') in text for text in system_texts)
            assert 'Тестовый ответ' in bot.session.sent
            async with create_session() as session:
                stats = (await session.execute(select(RequestStat).where(RequestStat.kind == 'group_chat'))).scalars().all()
                assert len(stats) == 1 and stats[0].credits > 0
            # Обычный участник открывает личный характер для этой группы.
            member = User(id=123456, is_bot=False, first_name='Member')
            member_start = Message(message_id=250, date=datetime.now(timezone.utc), chat=Chat(id=member.id, type='private'), from_user=member, text='/start')
            await dp.feed_update(bot, Update(update_id=510, message=member_start), settings=settings)
            async with create_session() as session:
                member_db = await session.get(DBUser, member.id)
                member_db.credits = Decimal('1000')
                await session.commit()
            mycmd = Message(message_id=251, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='/my_character@TestBot')
            await dp.feed_update(bot, Update(update_id=511, message=mycmd), settings=settings)
            mymenu = bot.session.messages[-1]
            mybutton = next(b for row in mymenu.reply_markup.inline_keyboard for b in row if b.callback_data.endswith(':bold'))
            wrong = CallbackQuery(id='other-person-menu', from_user=author, chat_instance='group', message=mymenu, data=mybutton.callback_data)
            await dp.feed_update(bot, Update(update_id=512, callback_query=wrong), settings=settings)
            async with create_session() as session:
                assert await personas.get_member(session, -100123, author.id) == 'inherit'
            mine = CallbackQuery(id='my-persona', from_user=member, chat_instance='group', message=mymenu, data=mybutton.callback_data)
            await dp.feed_update(bot, Update(update_id=513, callback_query=mine), settings=settings)
            async with create_session() as session:
                assert await personas.get_member(session, -100123, member.id) == 'bold'
                assert await personas.get_member(session, -100124, member.id) == 'inherit'
                assert await personas.get(session, 'group', -100123) == 'poet'
            member_question = Message(message_id=252, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='/ai@TestBot привет')
            await dp.feed_update(bot, Update(update_id=514, message=member_question), settings=settings)
            texts = [m.content for m in fake.calls[-1][1] if m.role == 'system']
            assert any(personas.instruction('bold') in text for text in texts)
            assert not any(personas.instruction('poet') in text for text in texts)
            from app.ai import history as ai_history
            assert texts[0] == ai_history.BOLD_SYSTEM_PROMPT
            # Полное меню для участников, доступное без команд.
            footer = bot.session.messages[-1]
            assert any(b.callback_data == 'g:menu:home' for row in footer.reply_markup.inline_keyboard for b in row)
            # Кнопка под стоимостью не должна перезаписывать сообщение с ценой.
            old_footer = footer.text
            footer_persona = CallbackQuery(id='footer-persona', from_user=member, chat_instance='group', message=footer, data='g:my_persona')
            sent_before_footer = bot.session.actions.count('sendMessage')
            await dp.feed_update(bot, Update(update_id=5141, callback_query=footer_persona), settings=settings)
            assert bot.session.actions.count('sendMessage') == sent_before_footer + 1
            assert bot.session.messages[-1].message_id != footer.message_id and footer.text == old_footer
            main_click = CallbackQuery(id='group-menu', from_user=member, chat_instance='group', message=footer, data='g:menu:home')
            await dp.feed_update(bot, Update(update_id=515, callback_query=main_click), settings=settings)
            group_main = bot.session.messages[-1]
            buttons = [b.callback_data for row in group_main.reply_markup.inline_keyboard for b in row]
            assert {'g:menu:ask', 'g:menu:history', 'g:my_persona', 'duelnew', 'g:menu:clearme', 'g:menu:admin'} <= set(buttons)
            # Главное меню → личный персонаж → выбор → возврат: одно сообщение.
            sent_before_nav = bot.session.actions.count('sendMessage')
            open_persona = CallbackQuery(id='open-persona-in-menu', from_user=member, chat_instance='group', message=group_main, data='g:my_persona')
            await dp.feed_update(bot, Update(update_id=5151, callback_query=open_persona), settings=settings)
            persona_screen = bot.session.messages[-1]
            assert persona_screen.message_id == group_main.message_id
            select_button = next(b for row in persona_screen.reply_markup.inline_keyboard for b in row if (b.callback_data or '').endswith(':bold'))
            select_persona = CallbackQuery(id='select-in-menu', from_user=member, chat_instance='group', message=persona_screen, data=select_button.callback_data)
            await dp.feed_update(bot, Update(update_id=5152, callback_query=select_persona), settings=settings)
            persona_screen = bot.session.messages[-1]
            back_data = next(b.callback_data for row in persona_screen.reply_markup.inline_keyboard for b in row if (b.callback_data or '').startswith('g:myback:'))
            foreign_back = CallbackQuery(id='foreign-back', from_user=author, chat_instance='group', message=persona_screen, data=back_data)
            edit_before = bot.session.actions.count('editMessageText')
            await dp.feed_update(bot, Update(update_id=5153, callback_query=foreign_back), settings=settings)
            assert bot.session.actions.count('editMessageText') == edit_before
            back = CallbackQuery(id='back-in-menu', from_user=member, chat_instance='group', message=persona_screen, data=back_data)
            await dp.feed_update(bot, Update(update_id=5154, callback_query=back), settings=settings)
            group_main = bot.session.messages[-1]
            assert group_main.message_id == persona_screen.message_id
            assert group_main.text.startswith('👥 Меню группы')
            assert bot.session.actions.count('sendMessage') == sent_before_nav
            denied_settings = CallbackQuery(id='no-admin-menu', from_user=member, chat_instance='group', message=group_main, data='g:menu:admin')
            await dp.feed_update(bot, Update(update_id=516, callback_query=denied_settings), settings=settings)
            assert 'администратор' in (bot.session.callback_answers[-1] or '')
            ask = CallbackQuery(id='ask-button', from_user=member, chat_instance='group', message=group_main, data='g:menu:ask')
            await dp.feed_update(bot, Update(update_id=517, callback_query=ask), settings=settings)
            invitation = bot.session.messages[-1].model_copy(update={'from_user': User(id=bot.id, is_bot=True, first_name='Bot')})
            assert invitation.text.startswith('💬 Вопрос для бота:')
            before = len(fake.calls)
            not_yours = Message(message_id=253, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='чужой ответ', reply_to_message=invitation)
            await dp.feed_update(bot, Update(update_id=518, message=not_yours), settings=settings)
            assert len(fake.calls) == before
            own_question = Message(message_id=254, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='тест вопроса из меню', reply_to_message=invitation)
            await dp.feed_update(bot, Update(update_id=519, message=own_question), settings=settings)
            assert len(fake.calls) == before + 1
            assert fake.calls[-1][1][-1].content == 'тест вопроса из меню'
            await dp.feed_update(bot, Update(update_id=520, message=own_question), settings=settings)
            assert len(fake.calls) == before + 1
            # Первое сообщение из меню открыло сеанс: только этот участник и группа.
            from app.handlers import groups as group_handlers
            assert group_handlers._group_session_active(-100123, member.id)
            paid_after_first = None
            async with create_session() as session:
                paid_after_first = (await session.get(DBUser, member.id)).credits
            original_bot_answer = next(m for m in reversed(bot.session.messages) if m.text == 'Тестовый ответ')
            followup = Message(message_id=260, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='продолжение без команды')
            await dp.feed_update(bot, Update(update_id=5201, message=followup), settings=settings)
            assert len(fake.calls) == before + 2
            history_contents = [m.content for m in fake.calls[-1][1]]
            assert 'тест вопроса из меню' in history_contents and 'продолжение без команды' in history_contents
            async with create_session() as session:
                from app.services.group_archive import search as archive_search
                entries = await archive_search(session, -100123, 'продолжение без команды')
                assert len(entries) == 1 and entries[0].answer == 'Тестовый ответ'
                assert (await session.get(DBUser, member.id)).credits < paid_after_first
            foreign_plain = Message(message_id=261, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='чужое обычное сообщение')
            other_group = Message(message_id=262, date=datetime.now(timezone.utc), chat=Chat(id=-100124, type='supergroup'), from_user=member, text='другая группа')
            reply_human = Message(message_id=263, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='другому человеку', reply_to_message=foreign_plain)
            for n, msg in enumerate((foreign_plain, other_group, reply_human), 5202):
                await dp.feed_update(bot, Update(update_id=n, message=msg), settings=settings)
            assert len(fake.calls) == before + 2
            session_footer = bot.session.messages[-1]
            foreign_stop = CallbackQuery(id='foreign-stop-chat', from_user=author, chat_instance='group', message=session_footer, data='g:menu:stopchat')
            await dp.feed_update(bot, Update(update_id=52041, callback_query=foreign_stop), settings=settings)
            assert group_handlers._group_session_active(-100123, member.id)
            stop = CallbackQuery(id='stop-chat', from_user=member, chat_instance='group', message=session_footer, data='g:menu:stopchat')
            await dp.feed_update(bot, Update(update_id=5205, callback_query=stop), settings=settings)
            assert not group_handlers._group_session_active(-100123, member.id)
            await dp.feed_update(bot, Update(update_id=5206, message=followup), settings=settings)
            assert len(fake.calls) == before + 2
            # Ответ на реальное сообщение бота работает и после остановки сеанса.
            direct = Message(message_id=264, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='ответ на сообщение бота', reply_to_message=original_bot_answer)
            await dp.feed_update(bot, Update(update_id=5207, message=direct), settings=settings)
            assert len(fake.calls) == before + 3
            assert 'продолжение без команды' in [m.content for m in fake.calls[-1][1]]
            async with create_session() as session:
                assert len(await archive_search(session, -100123, 'ответ на сообщение бота')) == 1
            # Истечение и перезапуск не запускают ИИ по обычной переписке.
            import time
            group_handlers._group_chat_sessions[(-100123, member.id)] = time.monotonic() - 1
            await dp.feed_update(bot, Update(update_id=5208, message=followup), settings=settings)
            assert len(fake.calls) == before + 3
            # Выключенную личную групповую память не включаем молча: предупреждаем.
            from app.database.models import GroupPreferences
            async with create_session() as session:
                prefs = await session.get(GroupPreferences, member.id)
                if not prefs:
                    prefs = GroupPreferences(user_id=member.id, memory_enabled=False, style='normal', length='standard')
                    session.add(prefs)
                else:
                    prefs.memory_enabled = False
                await session.commit()
            disabled_question = Message(message_id=265, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='память выключена вопрос', reply_to_message=original_bot_answer)
            await dp.feed_update(bot, Update(update_id=5209, message=disabled_question), settings=settings)
            assert len(fake.calls) == before + 4
            assert 'Групповая память выключена' in bot.session.messages[-1].text
            assert 'продолжение без команды' not in [m.content for m in fake.calls[-1][1]]
            disabled_history = CallbackQuery(id='disabled-history', from_user=member, chat_instance='group', message=group_main, data='g:menu:history')
            await dp.feed_update(bot, Update(update_id=5210, callback_query=disabled_history), settings=settings)
            assert 'Ваша групповая память выключена' in bot.session.messages[-1].text
            async with create_session() as session:
                assert await archive_search(session, -100123, 'память выключена вопрос') == []
                (await session.get(GroupPreferences, member.id)).memory_enabled = True
                await session.commit()
            # Общий разговор: оба явно соглашаются, личная история не переносится.
            from app.database.models import GroupSettings
            async with create_session() as session:
                config = await session.get(GroupSettings, -100123)
                if not config:
                    config = GroupSettings(chat_id=-100123, response_mode='mention', payer_mode='owner')
                    session.add(config)
                else:
                    config.payer_mode = 'owner'
                await session.commit()
            new_shared = CallbackQuery(id='shared-new', from_user=member, chat_instance='group', message=group_main, data='g:shared:new')
            await dp.feed_update(bot, Update(update_id=5300, callback_query=new_shared), settings=settings)
            invite = bot.session.messages[-1]
            assert 'каждого участника списывается' in invite.text
            confirm_data = next(b.callback_data for row in invite.reply_markup.inline_keyboard for b in row if (b.callback_data or '').startswith('g:shared:confirm:'))
            token = confirm_data.rsplit(':', 1)[-1]
            bad_join = CallbackQuery(id='before-confirm', from_user=author, chat_instance='group', message=invite, data='g:shared:join:' + token)
            await dp.feed_update(bot, Update(update_id=5301, callback_query=bad_join), settings=settings)
            assert 'ещё не подтвердил' in (bot.session.callback_answers[-1] or '')
            bad_confirm = CallbackQuery(id='foreign-confirm', from_user=author, chat_instance='group', message=invite, data=confirm_data)
            await dp.feed_update(bot, Update(update_id=5302, callback_query=bad_confirm), settings=settings)
            assert 'только автор' in (bot.session.callback_answers[-1] or '')
            confirm_shared = CallbackQuery(id='own-confirm', from_user=member, chat_instance='group', message=invite, data=confirm_data)
            await dp.feed_update(bot, Update(update_id=5303, callback_query=confirm_shared), settings=settings)
            ready_invite = bot.session.messages[-1]
            join = CallbackQuery(id='shared-join', from_user=author, chat_instance='group', message=ready_invite, data='g:shared:join:' + token)
            await dp.feed_update(bot, Update(update_id=5304, callback_query=join), settings=settings)
            from app.services import group_shared
            shared = group_shared.active(-100123, member.id)
            assert shared and group_shared.active(-100123, author.id) is shared
            assert group_shared.active(-100124, member.id) is None
            before_shared = len(fake.calls)
            async with create_session() as session:
                m_before = (await session.get(DBUser, member.id)).credits
                o_before = (await session.get(DBUser, author.id)).credits
            shared_first = Message(message_id=270, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='общая загадка 123')
            await dp.feed_update(bot, Update(update_id=5305, message=shared_first), settings=settings)
            assert len(fake.calls) == before_shared + 1
            first_context = [m.content for m in fake.calls[-1][1]]
            assert not any('тест вопроса из меню' in x for x in first_context)
            assert any('общая загадка 123' in x and str(member.id) in x for x in first_context)
            assert any('общий разговор двух участников' in x for x in first_context)
            async with create_session() as session:
                assert (await session.get(DBUser, member.id)).credits < m_before
                assert (await session.get(DBUser, author.id)).credits == o_before
            shared_second = Message(message_id=271, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='помнишь загадку?')
            await dp.feed_update(bot, Update(update_id=5306, message=shared_second), settings=settings)
            assert len(fake.calls) == before_shared + 2
            second_context = [m.content for m in fake.calls[-1][1]]
            assert any('общая загадка 123' in x and str(member.id) in x for x in second_context)
            assert any('помнишь загадку?' in x and str(author.id) in x for x in second_context)
            async with create_session() as session:
                assert (await session.get(DBUser, author.id)).credits < o_before
                assert len(await archive_search(session, -100123, 'общая загадка 123')) == 1
                assert len(await archive_search(session, -100123, 'помнишь загадку?')) == 1
            # Одновременные запросы двух участников идут последовательно и видят предыдущую реплику.
            entered, release = asyncio.Event(), asyncio.Event()
            class SequentialAI:
                def __init__(self): self.calls = []
                async def chat(self, model, messages, **kwargs):
                    self.calls.append((model, messages))
                    if len(self.calls) == 1:
                        entered.set()
                        await release.wait()
                    return ChatResult(text='Общий ответ', usage=Usage(tokens_in=20, tokens_out=10), latency_ms=10)
            seq = SequentialAI()
            registry.get_adapter = lambda *args: seq
            msg_a = Message(message_id=272, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='первая параллельная реплика')
            msg_b = Message(message_id=273, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='вторая параллельная реплика')
            pending_a = asyncio.create_task(dp.feed_update(bot, Update(update_id=53061, message=msg_a), settings=settings))
            await asyncio.wait_for(entered.wait(), 5)
            pending_b = asyncio.create_task(dp.feed_update(bot, Update(update_id=53062, message=msg_b), settings=settings))
            await asyncio.sleep(0.05)
            assert len(seq.calls) == 1
            release.set()
            await asyncio.wait_for(asyncio.gather(pending_a, pending_b), 5)
            assert len(seq.calls) == 2
            assert any('первая параллельная реплика' in m.content for m in seq.calls[1][1])
            registry.get_adapter = lambda *args: fake
            # Третий участник не может присоединиться или завершить чужой диалог.
            third = User(id=789456, is_bot=False, first_name='Third')
            bad_end = CallbackQuery(id='shared-foreign-end', from_user=third, chat_instance='group', message=ready_invite, data='g:shared:end:' + token)
            await dp.feed_update(bot, Update(update_id=5307, callback_query=bad_end), settings=settings)
            assert group_shared.active(-100123, member.id) is shared
            end = CallbackQuery(id='shared-end', from_user=author, chat_instance='group', message=ready_invite, data='g:shared:end:' + token)
            await dp.feed_update(bot, Update(update_id=5308, callback_query=end), settings=settings)
            assert group_shared.active(-100123, member.id) is None and shared.turns == []
            async with create_session() as session:
                (await session.get(GroupSettings, -100123)).payer_mode = 'sender'
                await session.commit()
            # Обычный участник ищет и листает общий архив кнопками.
            from app.services.group_archive import save as archive_save
            async with create_session() as session:
                for i in range(4):
                    await archive_save(session, -100123, member.id, f'особый запрос {i}', f'ответ {i}', 'free')
                await session.commit()
            history_click = CallbackQuery(id='history-menu', from_user=member, chat_instance='group', message=group_main, data='g:menu:history')
            await dp.feed_update(bot, Update(update_id=521, callback_query=history_click), settings=settings)
            history_menu = bot.session.messages[-1]
            search_click = CallbackQuery(id='search-menu', from_user=member, chat_instance='group', message=history_menu, data='g:menu:search')
            await dp.feed_update(bot, Update(update_id=522, callback_query=search_click), settings=settings)
            search_prompt = bot.session.messages[-1].model_copy(update={'from_user': User(id=bot.id, is_bot=True, first_name='Bot')})
            search_reply = Message(message_id=255, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=member, text='особый запрос', reply_to_message=search_prompt)
            count_before_search = len(fake.calls)
            await dp.feed_update(bot, Update(update_id=523, message=search_reply), settings=settings)
            assert len(fake.calls) == count_before_search
            results = bot.session.messages[-1]
            assert 'особый запрос' in results.text
            entry_button = next(b for row in results.reply_markup.inline_keyboard for b in row if b.callback_data.startswith('g:entry:'))
            full_entry = CallbackQuery(id='full-entry', from_user=member, chat_instance='group', message=results, data=entry_button.callback_data)
            await dp.feed_update(bot, Update(update_id=5231, callback_query=full_entry), settings=settings)
            assert '📄 Запись' in bot.session.messages[-1].text and 'особый запрос' in bot.session.messages[-1].text
            next_button = next(b for row in results.reply_markup.inline_keyboard for b in row if b.callback_data.startswith('g:hist:'))
            other_page = CallbackQuery(id='foreign-page', from_user=author, chat_instance='group', message=results, data=next_button.callback_data)
            await dp.feed_update(bot, Update(update_id=524, callback_query=other_page), settings=settings)
            assert 'другого участника' in (bot.session.callback_answers[-1] or '')
            next_click = CallbackQuery(id='next-page', from_user=member, chat_instance='group', message=results, data=next_button.callback_data)
            await dp.feed_update(bot, Update(update_id=525, callback_query=next_click), settings=settings)
            assert 'страница 2' in bot.session.messages[-1].text
            # Свой интервал можно задать ответом, только после повторной проверки прав.
            interval_denied = CallbackQuery(id='interval-denied', from_user=member, chat_instance='group', message=group_main, data='g:menu:interval')
            await dp.feed_update(bot, Update(update_id=526, callback_query=interval_denied), settings=settings)
            assert 'администратор' in (bot.session.callback_answers[-1] or '')
            interval = CallbackQuery(id='interval-owner', from_user=author, chat_instance='group', message=group_main, data='g:menu:interval')
            await dp.feed_update(bot, Update(update_id=527, callback_query=interval), settings=settings)
            interval_prompt = bot.session.messages[-1].model_copy(update={'from_user': User(id=bot.id, is_bot=True, first_name='Bot')})
            interval_reply = Message(message_id=256, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='123 сек', reply_to_message=interval_prompt)
            await dp.feed_update(bot, Update(update_id=528, message=interval_reply), settings=settings)
            from app.services.message_cleanup import manager as early_cleanup
            assert early_cleanup.chat_intervals[-100123] == 123
            # Проверяем команду и кнопки через реальный dispatcher, включая повторную проверку прав.
            from app.database.models import TrackedBotMessage
            async with create_session() as session:
                session.add(TrackedBotMessage(chat_id=-100123, message_id=777, sent_at=datetime.utcnow()))
                session.add(TrackedBotMessage(chat_id=-100999, message_id=778, sent_at=datetime.utcnow()))
                await session.commit()
            cmd_clear = Message(message_id=30, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/clear_bot_messages@TestBot')
            await dp.feed_update(bot, Update(update_id=30, message=cmd_clear), settings=settings)
            confirm_menu = bot.session.messages[-1]
            assert 'Найдено 1' in confirm_menu.text
            confirmation = confirm_menu.reply_markup.inline_keyboard[0][0].callback_data
            stranger = User(id=123456, is_bot=False, first_name='Stranger')
            forbidden = CallbackQuery(id='forbidden', from_user=stranger, chat_instance='test-chat', message=confirm_menu, data=confirmation)
            await dp.feed_update(bot, Update(update_id=31, callback_query=forbidden), settings=settings)
            assert not bot.session.deleted
            assert any('администратор' in (text or '') for text in bot.session.callback_answers)
            press = CallbackQuery(id='clean-confirm', from_user=author, chat_instance='test-chat', message=confirm_menu, data=confirmation)
            await dp.feed_update(bot, Update(update_id=32, callback_query=press), settings=settings)
            assert bot.session.deleted == [(-100123, 777)]
            assert any('Удалено: 1' in text for text in bot.session.sent)
            # Повторное подтверждение не выполняет действие снова.
            await dp.feed_update(bot, Update(update_id=33, callback_query=press), settings=settings)
            assert bot.session.deleted == [(-100123, 777)]
            # Кнопка очистки в меню группы также должна доходить до обработчика.
            settings_cmd = Message(message_id=31, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/group_settings@TestBot')
            await dp.feed_update(bot, Update(update_id=34, message=settings_cmd), settings=settings)
            group_menu = bot.session.messages[-1]
            button = next(b for row in group_menu.reply_markup.inline_keyboard for b in row if b.callback_data == 'g:clean_bot')
            press_button = CallbackQuery(id='clean-button', from_user=author, chat_instance='test-chat', message=group_menu, data=button.callback_data)
            await dp.feed_update(bot, Update(update_id=35, callback_query=press_button), settings=settings)
            assert 'Найдено 0' in bot.session.messages[-1].text
            # Кнопка истории должна срабатывать до запасного обработчика группы.
            history_button = next(b for row in group_menu.reply_markup.inline_keyboard for b in row if b.callback_data == 'g:history')
            history_press = CallbackQuery(id='history-button', from_user=stranger, chat_instance='test-chat', message=group_menu, data=history_button.callback_data)
            await dp.feed_update(bot, Update(update_id=350, callback_query=history_press), settings=settings)
            assert 'особый запрос' in bot.session.messages[-1].text
            # Запасной обработчик всё ещё блокирует личные меню в группе.
            unsafe = CallbackQuery(id='unsafe', from_user=author, chat_instance='test-chat', message=group_menu, data='u:deldata')
            await dp.feed_update(bot, Update(update_id=36, callback_query=unsafe), settings=settings)
            assert any('личном чате' in (text or '') for text in bot.session.callback_answers)

            # Автоудаление: меню и реальный callback через dispatcher, с отдельными правами.
            from app.services.message_cleanup import manager as cleanup_manager, CHAT_SETTING
            from app.services.settings_service import get_raw
            auto_button = next(b for row in group_menu.reply_markup.inline_keyboard for b in row if b.callback_data == 'g:autodelete')
            auto_open = CallbackQuery(id='auto-menu', from_user=author, chat_instance='test-chat', message=group_menu, data=auto_button.callback_data)
            await dp.feed_update(bot, Update(update_id=37, callback_query=auto_open), settings=settings)
            auto_menu = bot.session.messages[-1]
            assert 'Автоудаление сообщений бота' in auto_menu.text
            assert '/autodelete@TestBot 5 мин' in auto_menu.text
            choose = next(b for row in auto_menu.reply_markup.inline_keyboard for b in row if b.callback_data == 'g:autodel:300')
            forbidden_auto = CallbackQuery(id='auto-forbidden', from_user=stranger, chat_instance='test-chat', message=auto_menu, data=choose.callback_data)
            await dp.feed_update(bot, Update(update_id=38, callback_query=forbidden_auto), settings=settings)
            assert cleanup_manager.chat_intervals[-100123] == 123
            auto_pick = CallbackQuery(id='auto-pick', from_user=author, chat_instance='test-chat', message=auto_menu, data=choose.callback_data)
            await dp.feed_update(bot, Update(update_id=39, callback_query=auto_pick), settings=settings)
            assert cleanup_manager.chat_intervals[-100123] == 300
            assert 'Автоудаление в этой группе: 300 сек' in bot.session.messages[-1].text
            async with create_session() as session:
                assert await get_raw(session, CHAT_SETTING + '-100123') == '300'
            # Подключаем исходящую middleware к тестовому Telegram и проверяем таймер.
            bot.session.middleware(cleanup_manager.middleware)
            auto_command = Message(message_id=40, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/autodelete@TestBot 1 сек')
            await dp.feed_update(bot, Update(update_id=40, message=auto_command), settings=settings)
            confirmation_msg = bot.session.messages[-1]
            assert 'Автоудаление в этой группе: 1 сек' in confirmation_msg.text
            regular = await bot.send_message(-100123, 'Тестовое сообщение бота')
            await cleanup_manager._persist_queue()
            from app.database.models import PendingBotMessageDeletion
            from sqlalchemy import update
            from datetime import timedelta
            async with create_session() as session:
                notice = (await session.execute(select(PendingBotMessageDeletion).where(PendingBotMessageDeletion.chat_id == -100123, PendingBotMessageDeletion.message_id == confirmation_msg.message_id))).scalar_one()
                assert (notice.delete_after - notice.sent_at).total_seconds() == 30
                usual = (await session.execute(select(PendingBotMessageDeletion).where(PendingBotMessageDeletion.chat_id == -100123, PendingBotMessageDeletion.message_id == regular.message_id))).scalar_one()
                assert (usual.delete_after - usual.sent_at).total_seconds() == 1
                usual.delete_after = datetime.utcnow() - timedelta(seconds=1)
                await session.commit()
            await cleanup_manager._delete_due(bot)
            assert (-100123, regular.message_id) in bot.session.deleted
            assert (-100123, confirmation_msg.message_id) not in bot.session.deleted

            duel = Message(message_id=3, date=datetime.now(timezone.utc), chat=Chat(id=-100123, type='supergroup'), from_user=author, text='/duel@TestBot')
            await dp.feed_update(bot, Update(update_id=3, message=duel), settings=settings)
            assert any('Диалог двух ИИ' in text for text in bot.session.sent)
            menu = bot.session.messages[-1]
            data = menu.reply_markup.inline_keyboard[0][0].callback_data
            press = CallbackQuery(id='test-callback', from_user=author, chat_instance='test-chat', message=menu, data=data)
            sent_before = bot.session.actions.count('sendMessage')
            await dp.feed_update(bot, Update(update_id=4, callback_query=press), settings=settings)
            assert bot.session.actions.count('sendMessage') == sent_before
            assert bot.session.messages[-1].message_id == menu.message_id
            assert any('Выберите первую модель' in text for text in bot.session.sent)

            # Реальная маршрутизация aiogram: кнопка остановки приходит,
            # пока callback запуска ожидает медленного провайдера.
            from app.handlers import group_duel
            state = dp.fsm.get_context(bot=bot, chat_id=-100123, user_id=settings.owner_id)
            async with create_session() as session:
                owner = await session.get(DBUser, settings.owner_id)
                choices = await group_duel._available_models(session, owner, settings)
                a, b = choices[:2]
                aid, bid = a.id, b.id
            await state.set_state(group_duel.DuelStates.setup)
            await state.update_data(token='stoptest', turns=4, topic='Тема', model_a=aid, model_b=bid,
                                    confirmed_payer_mode='sender', confirmed_a=aid, confirmed_b=bid,
                                    confirmed_turns=4, confirmed_topic='Тема', confirmed_memory=True,
                                    confirmed_length='standard')
            entered = asyncio.Event()
            cancelled = asyncio.Event()
            class SlowAI:
                async def chat(self, model, messages, **kwargs):
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise
            registry.get_adapter = lambda *args: SlowAI()
            press_go = CallbackQuery(id='go', from_user=author, chat_instance='test-chat', message=menu, data='duel:stoptest:go')
            pending = asyncio.create_task(dp.feed_update(bot, Update(update_id=6, callback_query=press_go), settings=settings))
            await asyncio.wait_for(entered.wait(), 5)
            stop_message = next(m for m in reversed(bot.session.messages) if m.reply_markup and any(
                b.callback_data == 'duel:stoptest:stop' for row in m.reply_markup.inline_keyboard for b in row))
            press_stop = CallbackQuery(id='stop', from_user=author, chat_instance='test-chat', message=stop_message, data='duel:stoptest:stop')
            await asyncio.wait_for(dp.feed_update(bot, Update(update_id=7, callback_query=press_stop), settings=settings), 5)
            await asyncio.wait_for(pending, 5)
            assert cancelled.is_set()
            assert any('0/4 реплик' in text for text in bot.session.sent)
            assert await state.get_state() is None
            await bot.session.close()
            await dispose_db()

        asyncio.run(main())
    ''')
    env = dict(os.environ)
    env.update(BOT_TOKEN='123456789:TESTTOKEN_FOR_TESTS_abcdefabcdef', OWNER_ID='42',
               OPENAI_API_KEY='test-placeholder', DATABASE_URL=f'sqlite+aiosqlite:///{tmp_path / "routing.db"}')
    result = subprocess.run([sys.executable, '-c', program], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
