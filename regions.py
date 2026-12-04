import re

_OBLASTS = (
    "Вінницька область",
    "Волинська область",
    "Дніпропетровська область",
    "Донецька область",
    "Житомирська область",
    "Закарпатська область",
    "Запорізька область",
    "Івано-Франківська область",
    "Київська область",
    "Кіровоградська область",
    "Луганська область",
    "Львівська область",
    "Миколаївська область",
    "Одеська область",
    "Полтавська область",
    "Рівненська область",
    "Сумська область",
    "Тернопільська область",
    "Харківська область",
    "Херсонська область",
    "Хмельницька область",
    "Черкаська область",
    "Чернівецька область",
    "Чернігівська область",
    "м. Київ",
    "м. Севастополь",
)
ALL_OBLASTS = _OBLASTS

_CITY_ALIASES = {
    "київ": "м. Київ",
    "севастополь": "м. Севастополь",
    "харків": "Харківська область",
    "одеса": "Одеська область",
    "дніпро": "Дніпропетровська область",
    "запоріжжя": "Запорізька область",
    "миколаїв": "Миколаївська область",
    "суми": "Сумська область",
    "полтава": "Полтавська область",
    "чернігів": "Чернігівська область",
    "вінниця": "Вінницька область",
    "львів": "Львівська область",
    "івано-франківськ": "Івано-Франківська область",
    "тернопіль": "Тернопільська область",
    "хмельницький": "Хмельницька область",
    "черкаси": "Черкаська область",
    "кіровоград": "Кіровоградська область",
    "рівне": "Рівненська область",
    "луцьк": "Волинська область",
    "ужгород": "Закарпатська область",
    "чернівці": "Чернівецька область",
    "житомир": "Житомирська область",
    "херсон": "Херсонська область",
    "донецьк": "Донецька область",
    "луганськ": "Луганська область",
}

def _normalize_key(value: str) -> str:
    value = value.lower().replace("область", " ")
    value = value.replace("м.", " ").replace(".", " ").replace("-", " ")
    return " ".join(value.split())


_ALIASES: dict[str, str] = {}
for _name in _OBLASTS:
    _base = _name.removesuffix(" область").lower()
    _keys = {_base, _base.replace("м. ", "").strip()}
    if _base.endswith("ська"):
        _keys.add(_base[:-1])
    for _key in _keys:
        _ALIASES[_normalize_key(_key)] = _name
for _city, _oblast in _CITY_ALIASES.items():
    _ALIASES.setdefault(_normalize_key(_city), _oblast)
_ALIASES["місто київ"] = "м. Київ"


def normalize_oblast(raw: str | None) -> str | None:
    """Map a geocoder/API region name to the canonical name used by alerts.in.ua."""
    if not raw:
        return None
    key = _normalize_key(raw)
    if key in _ALIASES:
        return _ALIASES[key]
    parts = key.split()
    for _length in range(len(parts), 0, -1):
        candidate = " ".join(parts[:_length])
        if candidate in _ALIASES:
            return _ALIASES[candidate]
    return None


_PATTERNS: list[tuple[re.Pattern[str], str]] = []
for _alias, _oblast in sorted(_ALIASES.items(), key=lambda item: -len(item[0])):
    _alias_pattern = re.escape(_alias).replace(r"\ ", r"[\s-]?").replace(r"\-", r"[\s-]?")
    _suffix = r"[а-яіїєґ']*" if _alias.endswith("ськ") else r"(?![\w-])"
    _PATTERNS.append(
        (re.compile(rf"(?<![\w-]){_alias_pattern}{_suffix}", re.IGNORECASE), _oblast)
    )


def find_oblast_in_text(text: str) -> str | None:
    """Return a region only when the text identifies exactly one distinct region."""
    normalized = text.replace("м.", "м. ")
    matches: set[str] = set()
    for pattern, oblast in _PATTERNS:
        if pattern.search(normalized):
            matches.add(oblast)
    if len(matches) != 1:
        return None
    return matches.pop()
