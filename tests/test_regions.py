import pytest

from regions import find_oblast_in_text, normalize_oblast


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Київська область", "Київська область"),
        ("Київ", "м. Київ"),
        ("місто Київ", "м. Київ"),
        ("м. Київ", "м. Київ"),
        ("Миколаївська область", "Миколаївська область"),
        ("Івано-Франківська область", "Івано-Франківська область"),
        ("Запорізька область", "Запорізька область"),
        ("Севастополь", "м. Севастополь"),
        ("Харків", "Харківська область"),
        ("", None),
        (None, None),
        ("Unknown region", None),
    ],
)
def test_normalize_oblast(raw: str | None, expected: str | None) -> None:
    assert normalize_oblast(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ворог рухається у напрямку Київська область", "Київська область"),
        ("Шахеди в Миколаївській області", "Миколаївська область"),
        ("Балістика в Івано-Франківській області", "Івано-Франківська область"),
        ("Ракети у м. Київ", "м. Київ"),
        ("кабель і напрямок", None),
        ("Ракети в Київській області, далі рух у бік Сумської області", None),
        ("Київ та Київська область", None),
    ],
)
def test_find_oblast_in_text(text: str, expected: str | None) -> None:
    assert find_oblast_in_text(text) == expected
