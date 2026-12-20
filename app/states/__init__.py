"""FSM-состояния (машина состояний) бота."""

from aiogram.fsm.state import State, StatesGroup


class SupportStates(StatesGroup):
    """Создание обращения в поддержку."""
    category = State()
    description = State()
    attachments = State()
    confirm = State()
    reply = State()          # ответ пользователем в тикет
    rating = State()


class ModelSearchStates(StatesGroup):
    """Ожидание названия модели для поиска в каталоге."""
    waiting = State()


class PhotoAskStates(StatesGroup):
    """Вопрос к ранее отправленному фото."""
    waiting = State()


class DocAskStates(StatesGroup):
    """Вопрос к загруженному документу."""
    waiting = State()
    search = State()


class PromoStates(StatesGroup):
    """Активация промокода."""
    waiting_code = State()


class CreditPurchaseStates(StatesGroup):
    amount = State()


class PersonalCleanupStates(StatesGroup):
    interval = State()


class AdminStates(StatesGroup):
    """Административные формы."""
    user_search = State()
    user_message = State()       # личное сообщение пользователю
    limit_value = State()        # новое значение лимита
    broadcast_audience = State()
    broadcast_content = State()
    promo_code = State()
    promo_plan = State()
    promo_duration = State()
    promo_credits = State()
    promo_uses = State()
    rate_value = State()
    request_quota = State()
    nc_rate = State()
    model_nc_rate = State()
    provider_name = State()
    provider_base_url = State()
    provider_key = State()
    polza_key = State()
    model_provider = State()
    model_slug = State()
    model_display = State()
    model_price_in = State()
    model_price_out = State()
    model_allowed_plans = State()
    budget_value = State()
    auto_delete_interval = State()
