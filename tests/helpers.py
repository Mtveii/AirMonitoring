class FakeBot:
    def __init__(self, errors: dict[int, Exception] | None = None) -> None:
        self.sent: list[tuple[int, str, str | None]] = []
        self.errors = errors or {}

    async def send_message(self, chat_id: int, text: str, parse_mode: str | None = None) -> None:
        if chat_id in self.errors:
            raise self.errors.pop(chat_id)
        self.sent.append((chat_id, text, parse_mode))
