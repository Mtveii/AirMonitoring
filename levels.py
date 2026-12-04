ACTIVE_LEVELS = (1, 2, 3, 4, 5)
MAX_ACTIVE_LEVEL = max(ACTIVE_LEVELS)
MAX_STANDARD_LEVEL = 3
LEVEL_4_RADIUS_METERS = 800
LEVEL_5_RADIUS_METERS = 400

LEVELS: dict[int, tuple[str, str]] = {
    1: ("ℹ️", "Непідтверджене повідомлення"),
    2: ("🟡", "Тривога в області за даними джерел"),
    3: ("⚠️", "Термінове повідомлення каналу"),
    4: ("🟠", "Загроза в межах 800 м"),
    5: ("🔴", "Загроза в межах 400 м"),
}

LEVEL_HINTS: dict[int, str] = {
    1: "Повідомлення моніторингового каналу; може бути неточним і не є підтвердженням загрози",
    2: "Відкриті джерела повідомляють про тривогу в області; перевірте офіційний застосунок",
    3: "У тексті моніторингового каналу знайдено термінові слова; це не підтверджує пряму загрозу",
    4: "Близьке сповіщення, якщо відстань з урахуванням похибки не перевищує 800 м",
    5: "Найближче сповіщення, якщо відстань з урахуванням похибки не перевищує 400 м",
}


def level_icon(level: int) -> str:
    return LEVELS.get(level, LEVELS[1])[0]


def level_label(level: int) -> str:
    icon, title = LEVELS.get(level, LEVELS[1])
    return f"{icon} Рівень {level} — {title}"


def level_hint(level: int) -> str:
    return LEVEL_HINTS.get(level, LEVEL_HINTS[1])