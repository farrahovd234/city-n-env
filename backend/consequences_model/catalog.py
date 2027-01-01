"""Справочник сущностей, меток и текстов модели последствий.

Все числовые веса, пороги, коэффициенты и сроки вынесены в `config.json` (загрузчик — `config.py`).
Владельцы рычагов берутся из единого источника `economy.config.LEVER_OWNERS`.
"""

from __future__ import annotations

from economy.config import LEVER_OWNERS

from .config import active_model_version, horizon_months, timeline_months

# Совместимость с внешними импортами из web_backend.
MODEL_VERSION = active_model_version()
HORIZON_MONTHS = horizon_months()
TIMELINE_MONTHS = timeline_months()

# Идентификаторы ролей и полные подписи для отчётов.
ADMIN = "city_administration"
HOLDING = "industrial_holding"
REGION = "regional_government"
RESIDENTS = "city_residents"
NGO = "environmental_ngo"

ROLE_LABELS = {
    ADMIN: "Администрация города N",
    HOLDING: "Промышленный холдинг",
    REGION: "Региональная власть",
    RESIDENTS: "Жители города N",
    NGO: "Экологическая организация (НКО)",
}

# Идентификаторы рычагов протокола (11 активных в v6).
TIMELINE = "timeline"
PLANT_MODE = "plant_mode"
GUILT = "guilt"
TARIFFS = "tariffs_freeze"
TAX_RELIEF = "tax_relief"
SENSORS = "open_sensors"
MORATORIUM = "protest_moratorium"
WATER = "water_supply"
TECHNOLOGY = "technology"
PUBLIC_OVERSIGHT = "public_oversight"
PDK_PLAN = "pdk_plan"

# Активные условия текущего игрового пайплайна (v6, 11 рычагов).
# Владельцы всегда берутся из economy.config.LEVER_OWNERS без дублирования.
CONDITIONS = {
    TIMELINE: {"label": "Срок реконструкции", "owner": LEVER_OWNERS[TIMELINE]},
    PLANT_MODE: {"label": "Режим работы комбината", "owner": LEVER_OWNERS[PLANT_MODE]},
    GUILT: {"label": "Признание вины за аварию", "owner": LEVER_OWNERS[GUILT]},
    TARIFFS: {"label": "Заморозка тарифов ЖКХ", "owner": LEVER_OWNERS[TARIFFS]},
    TAX_RELIEF: {"label": "Налоговые льготы холдингу", "owner": LEVER_OWNERS[TAX_RELIEF]},
    SENSORS: {"label": "Открытые эко-датчики 24/7", "owner": LEVER_OWNERS[SENSORS]},
    MORATORIUM: {"label": "Мораторий на протесты и иски", "owner": LEVER_OWNERS[MORATORIUM]},
    WATER: {"label": "Гарантия питьевой воды", "owner": LEVER_OWNERS[WATER]},
    TECHNOLOGY: {"label": "Технология очистки", "owner": LEVER_OWNERS[TECHNOLOGY]},
    PUBLIC_OVERSIGHT: {"label": "Общественный экоконтроль (приёмка ОВОС)", "owner": LEVER_OWNERS[PUBLIC_OVERSIGHT]},
    PDK_PLAN: {"label": "План поэтапного снижения выбросов (ПДК)", "owner": LEVER_OWNERS[PDK_PLAN]},
}
CONDITION_DEFAULTS = {
    TIMELINE: 36,
    PLANT_MODE: "100%",
    GUILT: "shared",
    TARIFFS: False,
    TAX_RELIEF: False,
    SENSORS: False,
    MORATORIUM: False,
    WATER: False,
    TECHNOLOGY: "basic",
    PUBLIC_OVERSIGHT: False,
    PDK_PLAN: False,
}
PLANT_MODES = ("100%", "70%")
PLANT_REDUCED = "70%"
TECHNOLOGY_BASIC = "basic"
TECHNOLOGY_NDT = "ndt"
TECHNOLOGY_MODES = (TECHNOLOGY_BASIC, TECHNOLOGY_NDT)
TECHNOLOGY_LABELS = {TECHNOLOGY_BASIC: "базовый ремонт", TECHNOLOGY_NDT: "НДТ"}
GUILT_ON_HOLDING = "holding"
GUILT_ON_CITY = "city"
GUILT_LABELS = {"shared": "обоюдная (город и холдинг)", GUILT_ON_HOLDING: "на холдинге", GUILT_ON_CITY: "на городе"}

# Включённые «да/нет»-условия — обязательства владельца; режим комбината — при 70%; технология — при НДТ.
YES_NO_CONDITIONS = (WATER, TARIFFS, TAX_RELIEF, SENSORS, MORATORIUM, PUBLIC_OVERSIGHT, PDK_PLAN)
STANDALONE_CONDITIONS = (WATER, PLANT_MODE, SENSORS)
RECONSTRUCTION_LABEL = "Реконструкция очистных"
RECONSTRUCTION_OWNER = LEVER_OWNERS[TIMELINE]

# Голос по протоколу: None — воздержался (или не голосовал).
VOTE_LABELS = {True: "за", False: "против", None: "воздержался"}
GAME_VOTES = {"ЗА": True, "ПРОТИВ": False, "ВОЗДЕРЖАЛСЯ": None}

# Уровни исполнения обязательств.
FULL = "полностью"
PARTIAL = "частично"
NONE = "нет"

# Статусы для расширенной модели (v6, используется в metrics.py).
OVOS_RISK_LABELS = {"low": "низкий", "elevated": "повышенный", "critical": "критический"}
MAYOR_RESIGNATION = "Отставка и проверка СК"
MAYOR_REELECTED = "Переизбран с поддержкой"
MAYOR_CRITICIZED = "Удержал пост под критикой"
GOVERNOR_RED_ZONE = "Красная зона федерального центра"
GOVERNOR_LEADER = "Регион-лидер нацпроекта"
GOVERNOR_NEUTRAL = "Нейтральный статус"

# Каталог исходов (используется model.py и web_backend/results.py для подбора иллюстраций).
OUTCOMES = {
    "nedostroy": {
        "name": "Недострой",
        "rule": "очистные не введены к году 10",
        "description": "Через 10 лет очистные так и не введены. Река остаётся загрязнённой, временные меры к этому "
                       "времени свёрнуты, конфликт вокруг очистных продолжается.",
    },
    "second_accident": {
        "name": "Повторная авария",
        "rule": "после ввода очистных произошёл вторичный аварийный сброс",
        "description": "Очистные введены, но спустя несколько лет произошла повторная авария со вторичным сбросом. "
                       "Потери здоровья выросли, холдинг получил крупный внеплановый штраф, а доверие к проекту подорвано.",
    },
    "pdk_failure": {
        "name": "Сорванный план",
        "rule": "контрольные точки плана поэтапного снижения ПДК (6 и 12 мес.) сорваны",
        "description": "Обещанный план снижения выбросов ПДК сорван на контрольных точках: налоговая льгота и мораторий "
                       "на протесты утратили силу, холдингу начислен штраф, а конфликт с надзором и городом обострился.",
    },
    "without_residents": {
        "name": "Решили без жителей",
        "rule": "жители и НКО не поддержали протокол: голосовали против или воздержались",
        "description": "Протокол приняли без жителей и экологов: они его не поддержали. Работы идут, но решение "
                       "воспринимается как навязанное: недовольство и протестная активность сохраняются, "
                       "экологическая тема политизирована.",
    },
    "dolgostroy": {
        "name": "Долгострой",
        "rule": "очистные введены позже срока из протокола, а подвоз воды не обеспечен до ввода",
        "description": "Очистные введены позже срока из протокола, а подвоз воды на время работ не был "
                       "обеспечен полностью. Годы ожидания с перебоями в воде подорвали доверие к "
                       "исполнителям, недовольство жителей выросло.",
    },
    "industrial_slump": {
        "name": "Экология ценой застоя",
        "rule": "затяжной режим 70% мощности (дольше 24 мес.) вызвал отток жителей",
        "description": "Очистные введены, но длительное ограничение работы градообразующего комбината до 70% "
                       "сжало зарплаты, смежные подряды и спровоцировало ощутимый отток населения из города.",
    },
    "open_river": {
        "name": "Открытая река",
        "rule": "ввод в срок с технологией НДТ, полным исполнением обязательств, открытыми датчиками, приёмкой ОВОС, "
                "низким риском ОВОС, поддержкой жителей и НКО, без срыва ПДК и повторной аварии",
        "description": "Очистные модернизированы по технологии НДТ и введены в срок, а открытые датчики и общественная "
                       "приёмка ОВОС подтверждают чистоту реки. Конфликт закрыт, город и холдинг вышли на устойчивый рост.",
    },
    "closed_data": {
        "name": "Чистая вода, закрытые данные",
        "rule": "открытые датчики не включены в протокол или выполнены не полностью",
        "description": "Очистные работают, но открытых данных о реке нет: эко-датчики не поставлены или "
                       "работают не полностью, и истинное состояние реки неизвестно. Жители не "
                       "верят отчётам, недоверие держится.",
    },
    "compromise": {
        "name": "Компромисс",
        "rule": "запасной исход для принятого протокола",
        "description": "Очистные введены, общий проект состоялся. Разногласия сторон, сроки или полнота "
                       "исполнения обязательств потребовали компромисса.",
    },
    "each_for_self": {
        "name": "Каждый сам за себя",
        "rule": "протокол не принят, но модель рассчитала частичное исполнение самостоятельной меры",
        "description": "Общий протокол не принят. Отдельные стороны частично выполняют меры по реке или питьевой воде. "
                       "Общая реконструкция очистных остановлена.",
    },
    "stagnation": {
        "name": "Застой",
        "rule": "протокол не принят, самостоятельных мер по реке или питьевой воде нет",
        "description": "Протокол отклонён, самостоятельных мер по реке или питьевой воде нет. Очистные не реконструированы, "
                       "река остаётся загрязнённой, недовольство жителей растёт, конфликт администрации и "
                       "холдинга продолжается.",
    },
}
