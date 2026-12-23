"""Исторические данные для тестов совместимости существующих БД."""

# (name, display, kind, base_url_env, api_key_env, priority, enabled)
PROVIDERS_SEED: list[tuple[str, str, str, str, str | None, int, bool]] = [
    ("openai", "OpenAI", "openai_compatible", "openai_base_url", "OPENAI_API_KEY", 10, True),
    ("gemini", "Google Gemini", "openai_compatible", "gemini_base_url", "GEMINI_API_KEY", 15, True),
    ("deepseek", "DeepSeek", "openai_compatible", "deepseek_base_url", "DEEPSEEK_API_KEY", 20, True),
    ("anthropic", "Anthropic Claude", "anthropic", "anthropic_base_url", "ANTHROPIC_API_KEY", 25, True),
    ("groq", "Groq", "openai_compatible", "groq_base_url", "GROQ_API_KEY", 30, True),
    ("openrouter", "OpenRouter", "openai_compatible", "openrouter_base_url", "OPENROUTER_API_KEY", 40, True),
    ("mistral", "Mistral AI", "openai_compatible", "mistral_base_url", "MISTRAL_API_KEY", 45, True),
    ("polza", "Polza.ai", "openai_compatible", "polza_base_url", "POLZA_API_KEY", 48, False),
    ("ollama", "Ollama (локальный)", "openai_compatible", "ollama_base_url", None, 50, False),
]

# (provider, slug, display, category, caps, is_free, allowed_plans,
#  context, max_out, price_in, price_out, priority, is_default, description)
MODELS_SEED: list[tuple] = [
    ("openai", "gpt-6-luna", "GPT-6 Luna", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 8, True,
     "Быстрая модель OpenAI. Цену задайте в реестре."),
    ("openai", "gpt-6.3-astra", "GPT-6.3 Astra", "text", "text", False,
     "premium,pro", 0, 0, "0", "0", 5, False,
     "Флагманская модель OpenAI. Цену задайте в реестре."),
    ("deepseek", "deepseek-v4-flash", "DeepSeek V4 Flash", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 20, False,
     "Быстрая и дешёвая модель DeepSeek. Цену задайте в реестре."),
    ("deepseek", "deepseek-v4-pro", "DeepSeek V4 Pro", "text", "text", False,
     "premium,pro", 0, 0, "0", "0", 25, False,
     "Продвинутая модель DeepSeek. Цену задайте в реестре."),
    ("gemini", "gemini-3.6-flash", "Gemini 3.6 Flash", "text", "text,vision", False,
     "trial,premium,pro", 1000000, 65536, "1.5", "7.5", 12, False,
     "Быстрая мультимодальная модель Google (текст и изображения)."),
    ("gemini", "gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "text", "text,vision", False,
     "trial,premium,pro", 1000000, 65536, "0.3", "2.5", 18, False,
     "Самая дешёвая модель Google с поддержкой изображений."),
    ("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", "text", "text,vision", False,
     "premium,pro", 1000000, 64000, "0", "0", 22, False,
     "Claude Sonnet 5.5. Цену задайте в реестре."),
    ("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 28, False,
     "Быстрый Claude для массовых задач. Цену задайте в реестре."),
    ("groq", "openai/gpt-oss-120b", "GPT-OSS 120B (Groq)", "text", "text", True,
     "", 131072, 65536, "0.33", "0.71", 35, False,
     "Бесплатный тариф Groq (есть лимиты скорости)."),
    ("groq", "openai/gpt-oss-20b", "GPT-OSS 20B (Groq)", "text", "text", True,
     "", 131072, 65536, "0.17", "0.36", 38, False,
     "Бесплатный тариф Groq, компактная модель (лимиты скорости)."),
]

