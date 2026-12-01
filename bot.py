import asyncio
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from sqlalchemy.future import select
from config import settings
from database import async_session, User
from geo import reverse_geocode
from loguru import logger

router = Router()

DISCLAIMER_TEXT = (
    "⚠️ **УВАГА ТА ДИСКЛЕЙМЕР**\n\n"
    "Цей бот є **додатковим інформаційним трекером** загроз на основі відкритих даних та моніторингу.\n"
    "Він **НЕ є** основною системою оповіщення і не може гарантувати доставку сповіщень у беззвучному режимі вночі.\n\n"
    "Для критичного сповіщення про загрозу використовуйте виключно офіційний додаток **«Повітряна тривога»**!"
)

def get_main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📍 Поділитися геолокацією", request_location=True)]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )

def get_levels_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🟢 Рівень 1: Загальна тривога в області", callback_data="level_1")],
            [InlineKeyboardButton(text="🟡 Рівень 2: Рух у ваш напрямок (вектор)", callback_data="level_2")],
            [InlineKeyboardButton(text="🔴 Рівень 3: Пряма загроза / балістика", callback_data="level_3")]
        ]
    )

@router.message(Command("start"))
async def cmd_start(message: Message):
    welcome_text = (
        f" привіті! 👋 Я трекер повітряних загроз України.\n\n"
        f"{DISCLAIMER_TEXT}\n\n"
        f"Щоб почати, поділіться своєю геолокацією за допомогою кнопки нижче 👇\n"
        f"*(Ваші точні координати НЕ зберігаються — вони одразу конвертуються в район/громаду заради вашої безпеки)*"
    )
    await message.answer(welcome_text, parse_mode="Markdown", reply_markup=get_main_keyboard())

@router.message(F.location)
async def handle_location(message: Message):
    lat = message.location.latitude
    lon = message.location.longitude
    
    oblast, hromada = await reverse_geocode(lat, lon)
    
    if not oblast:
        await message.answer("❌ Не вдалося визначити регіон за вашими координатами. Спробуйте ще раз або введіть область вручну.")
        return

    async with async_session() as session:
        async with session.begin():
            result = await session.execute(select(User).where(User.chat_id == message.chat.id))
            user = result.scalar_one_or_none()
            
            if not user:
                user = User(id=message.from_user.id, chat_id=message.chat.id, oblast=oblast, hromada=hromada, alert_level=1)
                session.add(user)
            else:
                user.oblast = oblast
                user.hromada = hromada
            await session.commit()

    await message.answer(
        f"✅ Регіон успішно визначено:\n"
        f"📍 Область: **{oblast}**\n"
        f"🏘 Громада/Місто: **{hromada or 'Не визначено'}**\n\n"
        f"Тепер оберіть **рівень деталізації сповіщень**, який ви хочете отримувати:",
        parse_mode="Markdown",
        reply_markup=get_levels_keyboard()
    )

@router.callback_query(F.data.startswith("level_"))
async def handle_level_selection(callback: CallbackQuery):
    level = int(callback.data.split("_")[1])
    
    async with async_session() as session:
        async with session.begin():
            result = await session.execute(select(User).where(User.chat_id == callback.message.chat.id))
            user = result.scalar_one_or_none()
            if user:
                user.alert_level = level
                await session.commit()

    level_desc = {
        1: "🟢 Рівень 1 (Загальна тривога в області)",
        2: "🟡 Рівень 2 (Вектор руху / напрямок)",
        3: "🔴 Рівень 3 (Пряма загроза)"
    }.get(level, "Рівень 1")

    await callback.message.edit_text(
        f"⚙️ Налаштування збережено!\n\n"
        f"Обраний режим: **{level_desc}**\n\n"
        f"Ви отримуватимете сповіщення відповідно до цього рівня. Користуйтеся командою /settings для зміни налаштувань.",
        parse_mode="Markdown"
    )
    await callback.answer()

@router.message(Command("settings"))
async def cmd_settings(message: Message):
    async with async_session() as session:
        result = await session.execute(select(User).where(User.chat_id == message.chat.id))
        user = result.scalar_one_or_none()
        
        if not user:
            await message.answer("⚠️ Ви ще не налаштували локацію. Натисніть /start", reply_markup=get_main_keyboard())
            return
            
        await message.answer(
            f"⚙️ **Ваші поточні налаштування:**\n\n"
            f"📍 Область: {user.oblast}\n"
            f"🏘 Громада: {user.hromada or 'Не вказано'}\n"
            f"🎚 Рівень точності: {user.alert_level}\n\n"
            f"Щоб оновити геолокацію, надішліть її знову через кнопку нижче 👇",
            parse_mode="Markdown",
            reply_markup=get_main_keyboard()
        )
