LEVELS: dict[int, tuple[str, str]] = {
    1: ("🟢", "Можлива загроза області"),
    2: ("🟡", "Тривога в області"),
    3: ("🟠", "Вектор загрози"),
    4: ("🔴", "Пряма загроза області"),
    5: ("🚨", "Пряма загроза вам"),
}

LEVEL_HINTS: dict[int, str] = {
    1: "Неофіційний сигнал: можлива загроза вашій області, ще до оголошення тривоги",
    2: "Офіційна повітряна тривога в області",
    3: "Загроза рухається у ваш напрямок (вектор)",
    4: "Балістика або ракети прямують на вашу область",
    5: "Тільки пряма загроза вашому населеному пункту",
}


def level_icon(level: int) -> str:
    return LEVELS.get(level, LEVELS[1])[0]


def level_label(level: int) -> str:
    icon, title = LEVELS.get(level, LEVELS[1])
    return f"{icon} Рівень {level} — {title}"


def level_hint(level: int) -> str:
    return LEVEL_HINTS.get(level, LEVEL_HINTS[1])