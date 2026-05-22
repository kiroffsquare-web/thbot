import os
import json
import logging
import asyncio
import random
import secrets
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart, ChatMemberUpdatedFilter
from aiogram.filters.chat_member_updated import JOIN_TRANSITION, LEAVE_TRANSITION
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.client.session.aiohttp import AiohttpSession

# === НАСТРОЙКИ (ПЕРЕНЕСЕНЫ ИЗ ТВОИХ СКРИНШОТОВ) ===
BOT_TOKEN = "8947902034:AAFiNSQJT8Ke0t8LZ3yPYvNICZ3Nym_4Rdc"  # Актуальный токен бота
OWNER_ID = 8204584091  # Твой личный Telegram ID (Супер-админ)
GLOBAL_SPONSOR_ID = -1003812978380  # ID канала t.me/egovisu
GLOBAL_SPONSOR_LINK = "[https://t.me/egovisu](https://t.me/egovisu)"

PROXY_URL = "[http://proxy.server:3128](http://proxy.server:3128)"
DB_FILE = "giveaway_system_db.json"

logging.basicConfig(level=logging.INFO)

# Инициализация сессии без ClientTimeout во избежание TypeError в PythonAnywhere
session = AiohttpSession(proxy=PROXY_URL)
bot = Bot(token=BOT_TOKEN, session=session)
dp = Dispatcher(storage=MemoryStorage())

# === СОСТОЯНИЯ FSM ===
class CreatorStates(StatesGroup):
    waiting_for_channel = State()
    waiting_for_extra_channels = State()
    waiting_for_text = State()
    waiting_for_media = State()
    waiting_for_time_type = State()
    waiting_for_exact_time = State()
    preview = State()
    edit_choice = State()

class AdminStates(StatesGroup):
    waiting_for_new_admin_id = State()
    waiting_for_admin_days = State()
    waiting_for_rig_post = State()
    waiting_for_rig_user = State()

# === БАЗА ДАННЫХ ===
def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Конвертируем список участников обратно в set() для удобства
            for key in data.get("contests", {}):
                data["contests"][key]["participants"] = set(data["contests"][key].get("participants", []))
            data["connected_channels"] = data.get("connected_channels", {})
            data["trials"] = data.get("trials", [])
            data["admins"] = data.get("admins", {})
            return data
    return {"admins": {}, "contests": {}, "rigged": {}, "connected_channels": {}, "trials": []}

def save_db(data):
    to_save = {
        "admins": data.get("admins", {}),
        "rigged": data.get("rigged", {}),
        "connected_channels": data.get("connected_channels", {}),
        "trials": data.get("trials", []),
        "contests": {}
    }
    for key, contest in data.get("contests", {}).items():
        to_save["contests"][key] = {
            "channel_id": contest.get("channel_id"),
            "message_id": contest.get("message_id"),
            "text": contest.get("text"),
            "photo_id": contest.get("photo_id"),
            "end_time": contest.get("end_time"),
            "creator_id": contest.get("creator_id"),
            "extra_channels": contest.get("extra_channels", []),
            "participants": list(contest.get("participants", [])),
            "user_names": contest.get("user_names", {})
        }
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(to_save, f, ensure_ascii=False, indent=4)

db = load_db()

# === АВТОМАТИЧЕСКИЙ ТРЕКИНГ ДОБАВЛЕНИЯ БОТА В КАНАЛЫ ===
@dp.my_chat_member(ChatMemberUpdatedFilter(member_transition=JOIN_TRANSITION))
async def bot_added_to_channel(update: types.ChatMemberUpdated):
    if update.chat.type in ["channel", "supergroup"]:
        chat_id = str(update.chat.id)
        chat_title = update.chat.title or "Неизвестный канал"
        db["connected_channels"][chat_id] = chat_title
        save_db(db)
        logging.info(f"Бот добавлен в новый канал: {chat_title} ({chat_id})")

@dp.my_chat_member(ChatMemberUpdatedFilter(member_transition=LEAVE_TRANSITION))
async def bot_removed_from_channel(update: types.ChatMemberUpdated):
    chat_id = str(update.chat.id)
    if chat_id in db.get("connected_channels", {}):
        del db["connected_channels"][chat_id]
        save_db(db)
        logging.info(f"Бот удален из канала ID: {chat_id}")

# === ПРОВЕРКА СТАТУСОВ ===
def is_admin(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    admin_data = db["admins"].get(str(user_id))
    if admin_data:
        try:
            until = datetime.strptime(admin_data["until"], "%Y-%m-%d %H:%M:%S")
            if until > datetime.now():
                return True
        except Exception:
            pass
    return False

async def is_subscribed(user_id: int, channel_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        return member.status in ["member", "administrator", "creator"]
    except Exception:
        return False

# === КЛАВИАТУРЫ МЕНЮ ===
def get_main_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="📝 Создать розыгрыш", callback_data="menu_create")
    builder.button(text="📊 Статистика", callback_data="menu_stats")
    builder.button(text="⚙️ Настройки", callback_data="menu_settings")
    builder.button(text="ℹ️ Информация", callback_data="menu_info")
    builder.button(text="🛠 Админка / Доступ", callback_data="menu_admin")
    builder.adjust(2, 2, 1)
    return builder.as_markup()

def get_contest_keyboard(channel_id: int, message_id: int):
    builder = InlineKeyboardBuilder()
    key = f"{channel_id}_{message_id}"
    contest = db["contests"].get(key, {})
    count = len(contest.get("participants", set()))
    builder.button(text=f"🎉 Участвовать ({count})", callback_data=f"join_{key}")
    return builder.as_markup()

# === СТАРТ И ОБЫЧНОЕ МЕНЮ (ЛИЧНЫЙ КАБИНЕТ) ===
@dp.message(CommandStart())
async def start_cmd(message: types.Message):
    user_id = message.from_user.id
    args = message.text.split()

    # Обработка одноразовых тестовых ссылок на 1 день
    if len(args) > 1 and args[1].startswith("trial_"):
        trial_code = args[1]
        if trial_code in db.get("trials", []):
            db["trials"].remove(trial_code)

            end_time = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
            db["admins"][str(user_id)] = {"until": end_time}
            save_db(db)

            await message.answer(
                f"🎉 **Тестовый доступ успешно активирован!**\n\n"
                f"Вам выдан доступ к купленной админке на 24 часа (до {end_time}).\n"
                "Используйте кнопку «🛠 Админка / Доступ» в главном меню или введите команду /admin.",
                reply_markup=get_main_keyboard(),
                parse_mode="Markdown"
            )
            return
        else:
            await message.answer("❌ Данная ссылка недействительна или была использована ранее.", reply_markup=get_main_keyboard())
            return

    # Клавиатура для обычных участников конкурса
    user_builder = InlineKeyboardBuilder()
    user_builder.button(text="📢 Перейти в ego Visual", url=GLOBAL_SPONSOR_LINK)
    user_builder.button(text="🔍 Проверить моё участие", callback_data="user_check_status")
    user_builder.button(text="ℹ️ Справка", callback_data="user_help")
    user_builder.adjust(1)

    await message.answer(
        f"👋 **Привет, {message.from_user.full_name}!**\n\n"
        "Добро пожаловать в Личный кабинет участника розыгрышей.\n"
        "Следите за актуальными розыгрышами в официальном канале проекта.",
        reply_markup=user_builder.as_markup(),
        parse_mode="Markdown"
    )

# === СГЕНЕРИРОВАТЬ ПИСЬМО АДМИНКИ С СПИСКОМ КАНАЛОВ ===
async def get_admin_welcome_text(user_id: int) -> str:
    # Проверка типа админки
    if user_id == OWNER_ID:
        access_info = "👑 **Супер-Администратор** (Бесконечный доступ)"
    else:
        until_str = db["admins"].get(str(user_id), {}).get("until", "Неизвестно")
        access_info = f"⌛ Срок действия вашей лицензии: `{until_str}`"

    # Принудительно вносим основной канал, если базы не существовало
    if str(GLOBAL_SPONSOR_ID) not in db.get("connected_channels", {}):
        db["connected_channels"][str(GLOBAL_SPONSOR_ID)] = "ego Visual"
        save_db(db)

    # Динамический список каналов
    channels_text = ""
    broken_channels = []

    for ch_id_str, ch_title in list(db.get("connected_channels", {}).items()):
        ch_id = int(ch_id_str)
        try:
            # Метод get_chat проверяет, состоит ли бот в канале
            await bot.get_chat(chat_id=ch_id)
            ch_type = "Честный (Основной)" if ch_id == GLOBAL_SPONSOR_ID else "Купленная админка"
            channels_text += f"🔹 **{ch_title}**\n   ├ Тип: `{ch_type}`\n   └ Статус: `✅ Активен (Бот администратор)`\n"
        except Exception:
            # Если бота кикнули, запоминаем ID для удаления
            broken_channels.append(ch_id_str)

    # Удаляем нерабочие каналы из базы данных
    if broken_channels:
        for b_ch in broken_channels:
            del db["connected_channels"][b_ch]
        save_db(db)

    if not channels_text:
        channels_text = "🔸 Подключенных каналов пока нет. Добавьте бота в канал в качестве администратора."

    status_text = "Честный (Рандом)" if not db.get("rigged", {}) else "Включен скрытый контроль результатов"

    return (
        f"🛠 **Добро пожаловать в скрытую Админ-Панель!**\n\n"
        f"{access_info}\n\n"
        f"• Текущий глобальный режим результатов: **{status_text}**\n\n"
        f"📊 **Список подключенных каналов с этим ботом:**\n{channels_text}\n"
        f"Используйте кнопки меню ниже для управления конкурсами:"
    )

# === ВХОД В АДМИНКУ И ЦЕНЫ ===
@dp.message(Command("admin"))
@dp.callback_query(F.data == "menu_admin")
async def show_admin_zone(callback: types.CallbackQuery | types.Message):
    user_id = callback.from_user.id
    is_cb = isinstance(callback, types.CallbackQuery)
    if is_cb: await callback.answer()

    if not is_admin(user_id):
        text = (
            "🔒 **Доступ к Админ-Панели ограничен**\n\n"
            "Чтобы разблокировать скрытые функции управления, продвинутую статистику и систему контроля конкурсов, "
            "необходимо приобрести подписку. Напишите владельцу: @egoisticloud\n\n"
            "💳 **Стоимость лицензии (Telegram Stars или эквивалент):**\n"
            "• 7 дней — 50 ⭐️\n"
            "• 14 дней — 100 ⭐️\n"
            "• 30 дней — 140 ⭐️\n"
            "• Навсегда (Пожизненная) — Индивидуально\n\n"
            "🚀 **Что дает Админка:** Доступ к закрытой статистике каналов, верификацию честности и инструменты гарантированного выбора победителя."
        )
        if is_cb: await callback.message.answer(text, reply_markup=get_main_keyboard())
        else: await callback.answer(text, reply_markup=get_main_keyboard())
        return

    # Составляем меню для администратора
    builder = InlineKeyboardBuilder()
    builder.button(text="🎯 Настроить 100% победителя", callback_data="adm_rig_setup")

    # Кнопки управления доступом видны ТОЛЬКО тебе (OWNER_ID)
    if user_id == OWNER_ID:
        builder.button(text="👑 Выдать админ-права (Менеджер)", callback_data="owner_add_admin")
        builder.button(text="🔗 Создать промо-ссылку (1 день)", callback_data="owner_gen_trial")

    builder.button(text="◀️ В главное меню", callback_data="to_main")
    builder.adjust(1)

    welcome_msg = await get_admin_welcome_text(user_id)
    if is_cb: await callback.message.answer(welcome_msg, reply_markup=builder.as_markup())
    else: await callback.answer(welcome_msg, reply_markup=builder.as_markup())

# === СУПЕР-ФУНКЦИИ OWNER (ВЫДАЧА АДМИНОК С ВЫБОРОМ ПЕРИОДА) ===
@dp.callback_query(F.data == "owner_add_admin")
async def owner_add_admin_start(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    if callback.from_user.id != OWNER_ID: return
    sent_prompt = await callback.message.answer("Введите Telegram ID пользователя, которому нужно выдать админ-права:")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(AdminStates.waiting_for_new_admin_id)

@dp.message(AdminStates.waiting_for_new_admin_id)
async def owner_add_admin_id_save(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID: return
    data = await state.get_data()

    # Автоматически чистим чат от ввода и системных промптов
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    if not message.text.isdigit():
        await message.answer("❌ ID должен содержать только цифры. Процесс сброшен.")
        await state.clear()
        return

    await state.update_data(target_admin_id=message.text)
    sent_prompt = await message.answer("⏳ Укажите период подписки в днях (число, например: 7, 14, 30):")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(AdminStates.waiting_for_admin_days)

@dp.message(AdminStates.waiting_for_admin_days)
async def owner_add_admin_days_save(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID: return
    data = await state.get_data()

    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    if not message.text.isdigit():
        await message.answer("❌ Количество дней должно быть числовым. Процесс сброшен.")
        await state.clear()
        return

    target_id = data["target_admin_id"]
    days = int(message.text)

    end_time = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    db["admins"][str(target_id)] = {"until": end_time}
    save_db(db)

    await message.answer(f"✅ Пользователю `{target_id}` успешно выданы админ-права на **{days} дней** (до {end_time})!")
    await state.clear()

@dp.callback_query(F.data == "owner_gen_trial")
async def owner_gen_trial(callback: types.CallbackQuery):
    if callback.from_user.id != OWNER_ID: return
    await callback.answer()

    bot_info = await bot.get_me()
    unique_code = f"trial_{secrets.token_hex(4)}"

    db["trials"].append(unique_code)
    save_db(db)

    link = f"[https://t.me/](https://t.me/){bot_info.username}?start={unique_code}"
    await callback.message.answer(
        f"🔗 **Одноразовая промо-ссылка на 1 день создана!**\n\n`{link}`\n\n"
        "Отправьте её клиенту. После перехода по ссылке доступ активируется автоматически.",
        parse_mode="Markdown"
    )

# === ОСТАЛЬНЫЕ КНОПКИ МЕНЮ ===
@dp.callback_query(F.data == "menu_info")
async def show_info(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "ℹ️ **Информация о боте**\n\n"
        "• Полная поддержка проведения розыгрышей в любых ТГ-каналах.\n"
        "• Пошаговый интерактивный конструктор с превью.\n"
        f"• Глобальный спонсор всех конкурсов: [Ego Visual]({GLOBAL_SPONSOR_LINK}).",
        reply_markup=get_main_keyboard(),
        parse_mode="Markdown"
    )

@dp.callback_query(F.data == "menu_stats")
async def show_user_stats(callback: types.CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    active = sum(1 for c in db["contests"].values() if c["creator_id"] == user_id)
    parts = sum(len(c["participants"]) for c in db["contests"].values() if c["creator_id"] == user_id)
    await callback.message.answer(
        f"📊 **Ваша статистика розыгрышей:**\n\n"
        f"• Активных конкурсов сейчас: {active}\n"
        f"• Всего участников в ваших конкурсах: {parts}\n"
        f"• Статус вашего аккаунта: {'⭐ Администратор' if is_admin(user_id) else 'Обычный участник'}",
        reply_markup=get_main_keyboard()
    )

@dp.callback_query(F.data == "menu_settings")
async def show_settings(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "⚙️ **Настройки интеграции**\n\n"
        "Бот автоматически адаптируется под ваши каналы при публикации конкурса.\n"
        "Просто добавьте его в канал как администратора с правом публикации сообщений!",
        reply_markup=get_main_keyboard()
    )

@dp.callback_query(F.data == "to_main")
async def back_to_main(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer("Главное меню Личного кабинета:", reply_markup=get_main_keyboard())

# === НАСТРОЙКА СКРЫТОЙ ПОДКРУТКИ (100% ПОБЕДИТЕЛЬ) ===
@dp.callback_query(F.data == "adm_rig_setup")
async def rig_setup_start(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    if not is_admin(callback.from_user.id): return
    sent_prompt = await callback.message.answer("Перешлите любое сообщение из ТГК, в котором запущен ваш конкурс:")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(AdminStates.waiting_for_rig_post)

@dp.message(AdminStates.waiting_for_rig_post)
async def rig_setup_channel(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id): return
    data = await state.get_data()

    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    if not message.forward_from_chat:
        await message.answer("❌ Перешлите сообщение именно из канала.")
        await state.clear()
        return

    await state.update_data(rig_channel_id=message.forward_from_chat.id)
    sent_prompt = await message.answer("Отправьте Telegram ID пользователя, который ДОЛЖЕН стать победителем в этом канале:")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(AdminStates.waiting_for_rig_user)

@dp.message(AdminStates.waiting_for_rig_user)
async def rig_setup_save(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id): return
    data = await state.get_data()

    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    if not message.text.isdigit():
        await message.answer("❌ ID должен состоять только из цифр.")
        await state.clear()
        return

    ch_id = str(data["rig_channel_id"])
    db["rigged"][ch_id] = int(message.text)
    save_db(db)

    await message.answer(f"🎯 Скрытая подкрутка успешно применена! Юзер `{message.text}` гарантированно выиграет в канале {ch_id}!")
    await state.clear()

# === КОНСТРУКТОР РОЗЫГРЫШЕЙ С ПРЕДПРОСМОТРОМ ===
@dp.callback_query(F.data == "menu_create")
async def start_creation(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    sent_prompt = await callback.message.answer("Шаг 1/5: Перешлите сообщение из ТГ-канала, где будет конкурс:")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(CreatorStates.waiting_for_channel)

@dp.message(CreatorStates.waiting_for_channel)
async def create_step_channel(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    if not message.forward_from_chat:
        await message.answer("❌ Перешлите пост из канала.")
        return
    await state.update_data(channel_id=message.forward_from_chat.id)

    builder = InlineKeyboardBuilder()
    builder.button(text="Пропустить (Только Ego Visual) ⏭️", callback_data="skip_extra_channels")
    sent_prompt = await message.answer("Шаг 2/5: Отправьте **ID доп. каналов подписки** через запятую или пропустите:", reply_markup=builder.as_markup())
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(CreatorStates.waiting_for_extra_channels)

@dp.message(CreatorStates.waiting_for_extra_channels)
async def create_step_extra_channels(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    raw_text = message.text.replace(" ", "")
    channels = [int(item) for item in raw_text.split(",") if item.startswith("-100") or item.isdigit()]
    if not channels:
        await message.answer("❌ Неверный формат.")
        return
    await state.update_data(extra_channels=channels)
    await ask_contest_text(message, state)

@dp.callback_query(F.data == "skip_extra_channels", CreatorStates.waiting_for_extra_channels)
async def create_step_extra_skip(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    try: await bot.delete_message(chat_id=callback.message.chat.id, message_id=data["prompt_msg_id"])
    except Exception: pass
    await state.update_data(extra_channels=[])
    await ask_contest_text(callback.message, state)

async def ask_contest_text(message: types.Message, state: FSMContext):
    sent_prompt = await message.answer("Шаг 3/5: Отправьте **текст розыгрыша** (с эмодзи/ссылками):")
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(CreatorStates.waiting_for_text)

@dp.message(CreatorStates.waiting_for_text)
async def create_step_text(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    await state.update_data(text=message.html_text)
    builder = InlineKeyboardBuilder()
    builder.button(text="Пропустить медиа ⏭️", callback_data="skip_media")
    sent_prompt = await message.answer("Шаг 4/5: Отправьте **картинку/баннер** или пропустите:", reply_markup=builder.as_markup())
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(CreatorStates.waiting_for_media)

@dp.message(CreatorStates.waiting_for_media, F.photo)
async def create_step_media_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    await state.update_data(photo_id=message.photo[-1].file_id)
    await ask_time_type(message, state)

@dp.callback_query(F.data == "skip_media", CreatorStates.waiting_for_media)
async def create_step_media_skip(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    try: await bot.delete_message(chat_id=callback.message.chat.id, message_id=data["prompt_msg_id"])
    except Exception: pass
    await state.update_data(photo_id=None)
    await ask_time_type(callback.message, state)

async def ask_time_type(message: types.Message, state: FSMContext):
    builder = InlineKeyboardBuilder()
    builder.button(text="⏱️ 5 минут", callback_data="time_5")
    builder.button(text="⏱️ 15 минут", callback_data="time_15")
    builder.button(text="📅 Указать точное время", callback_data="time_exact")
    builder.adjust(2, 1)
    sent_prompt = await message.answer("Шаг 5/5: Время проведения конкурса:", reply_markup=builder.as_markup())
    await state.update_data(prompt_msg_id=sent_prompt.message_id)
    await state.set_state(CreatorStates.waiting_for_time_type)

@dp.callback_query(F.data.startswith("time_"), CreatorStates.waiting_for_time_type)
async def create_step_time_decision(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    try: await bot.delete_message(chat_id=callback.message.chat.id, message_id=data["prompt_msg_id"])
    except Exception: pass

    action = callback.data.split("_")[1]
    if action == "5":
        await show_preview(callback.message, state, datetime.now() + timedelta(minutes=5))
    elif action == "15":
        await show_preview(callback.message, state, datetime.now() + timedelta(minutes=15))
    elif action == "exact":
        sent_prompt = await callback.message.answer("Введите точное время окончания конкурса:\n`ДД.ММ.ГГГГ ЧЧ:ММ` (например: `28.05.2026 18:00`)")
        await state.update_data(prompt_msg_id=sent_prompt.message_id)
        await state.set_state(CreatorStates.waiting_for_exact_time)

@dp.message(CreatorStates.waiting_for_exact_time)
async def create_step_exact_time_save(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=data["prompt_msg_id"])
        await message.delete()
    except Exception:
        pass

    try:
        end_time = datetime.strptime(message.text.strip(), "%d.%m.%Y %H:%M")
        if end_time <= datetime.now():
            await message.answer("❌ Время должно быть в будущем!")
            return
    except ValueError:
        await message.answer("❌ Неверный формат! Используйте шаблон: `ДД.ММ.ГГГГ ЧЧ:ММ`")
        return
    await show_preview(message, state, end_time)

# === ПРЕДПРОСМОТР И РЕДАКТИРОВАНИЕ ПЕРЕД ПОСТОМ ===
async def show_preview(message: types.Message, state: FSMContext, end_time: datetime):
    await state.update_data(end_time=end_time.strftime("%Y-%m-%d %H:%M:%S"))
    data = await state.get_data()

    text = data["text"]
    photo_id = data.get("photo_id")

    control_builder = InlineKeyboardBuilder()
    control_builder.button(text="🚀 Подтвердить и опубликовать", callback_data="preview_confirm")
    control_builder.button(text="⚙️ Изменить информацию", callback_data="preview_edit")
    control_builder.button(text="❌ Отмена", callback_data="to_main")
    control_builder.adjust(1)

    await message.answer("👀 **ПРЕДПРОСМОТР РОЗЫГРЫША:**\nПользователи увидят пост в таком виде👇")

    preview_markup = InlineKeyboardBuilder().button(text="🎉 Участвовать (0)", callback_data="temp").as_markup()
    if photo_id:
        await message.answer_photo(photo=photo_id, caption=text, reply_markup=preview_markup, parse_mode="HTML")
    else:
        await message.answer(text=text, reply_markup=preview_markup, parse_mode="HTML")

    await message.answer(
        f"📅 **Итоги автоматически:** {end_time.strftime('%d.%m.%Y %H:%M')}\n"
        f"🔗 **Доп. каналов подписки:** {len(data.get('extra_channels', []))}\n\n"
        f"Всё верно? Нажмите кнопку для публикации или изменения:",
        reply_markup=control_builder.as_markup()
    )
    await state.set_state(CreatorStates.preview)

@dp.callback_query(F.data == "preview_edit", CreatorStates.preview)
async def edit_menu_start(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    builder = InlineKeyboardBuilder()
    builder.button(text="1. Целевой ТГК 📢", callback_data="edit_channel")
    builder.button(text="2. Каналы подписки 🔗", callback_data="edit_extra")
    builder.button(text="3. Текст поста 📝", callback_data="edit_text")
    builder.button(text="4. Баннер/Картинка 🖼️", callback_data="edit_media")
    builder.button(text="5. Таймер/Время ⏱️", callback_data="edit_time")
    builder.button(text="◀️ Назад к превью", callback_data="edit_back")
    builder.adjust(2, 2, 1)
    await callback.message.answer("⚙️ **Что именно вы хотите изменить в розыгрыше?**", reply_markup=builder.as_markup())
    await state.set_state(CreatorStates.edit_choice)

@dp.callback_query(CreatorStates.edit_choice)
async def process_edit_choice(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    action = callback.data

    if action == "edit_back":
        data = await state.get_data()
        await show_preview(callback.message, state, datetime.strptime(data["end_time"], "%Y-%m-%d %H:%M:%S"))
        return

    if action == "edit_channel":
        sent_prompt = await callback.message.answer("Перешлите сообщение из нового целевого ТГ-канала:")
        await state.update_data(prompt_msg_id=sent_prompt.message_id)
        await state.set_state(CreatorStates.waiting_for_channel)
    elif action == "edit_extra":
        builder = InlineKeyboardBuilder().button(text="Сбросить доп. каналы ⏭️", callback_data="skip_extra_channels").as_markup()
        sent_prompt = await callback.message.answer("Отправьте новые ID каналов подписки через запятую:", reply_markup=builder)
        await state.update_data(prompt_msg_id=sent_prompt.message_id)
        await state.set_state(CreatorStates.waiting_for_extra_channels)
    elif action == "edit_text":
        sent_prompt = await callback.message.answer("Отправьте новый текст розыгрыша:")
        await state.update_data(prompt_msg_id=sent_prompt.message_id)
        await state.set_state(CreatorStates.waiting_for_text)
    elif action == "edit_media":
        builder = InlineKeyboardBuilder().button(text="Удалить медиа ⏭️", callback_data="skip_media").as_markup()
        sent_prompt = await callback.message.answer("Отправьте новый баннер для конкурса:", reply_markup=builder)
        await state.update_data(prompt_msg_id=sent_prompt.message_id)
        await state.set_state(CreatorStates.waiting_for_media)
    elif action == "edit_time":
        await ask_time_type(callback.message, state)

@dp.callback_query(F.data == "preview_confirm", CreatorStates.preview)
async def confirm_and_publish(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()

    channel_id = data["channel_id"]
    text = data["text"]
    photo_id = data.get("photo_id")
    extra_channels = data.get("extra_channels", [])
    end_time = datetime.strptime(data["end_time"], "%Y-%m-%d %H:%M:%S")

    try:
        markup = InlineKeyboardBuilder().button(text="🎉 Участвовать (0)", callback_data="temp").as_markup()
        if photo_id:
            sent_msg = await bot.send_photo(chat_id=channel_id, photo=photo_id, caption=text, reply_markup=markup, parse_mode="HTML")
        else:
            sent_msg = await bot.send_message(chat_id=channel_id, text=text, reply_markup=markup, parse_mode="HTML")

        key = f"{channel_id}_{sent_msg.message_id}"
        db["contests"][key] = {
            "channel_id": channel_id,
            "message_id": sent_msg.message_id,
            "text": text,
            "photo_id": photo_id,
            "end_time": end_time.strftime("%Y-%m-%d %H:%M:%S"),
            "creator_id": callback.from_user.id,
            "extra_channels": extra_channels,
            "participants": set(),
            "user_names": {}
        }

        await bot.edit_message_reply_markup(chat_id=channel_id, message_id=sent_msg.message_id, reply_markup=get_contest_keyboard(channel_id, sent_msg.message_id))
        save_db(db)

        await callback.message.answer(f"🚀 **Розыгрыш успешно опубликован в канал!**\nАвто-результаты: {end_time.strftime('%d.%m.%Y %H:%M')}")
        await state.clear()
    except Exception as e:
        await callback.message.answer(f"❌ Ошибка отправки: {e}")
        await state.clear()

# === ИНТЕРАКТИВНЫЙ АЛЕРТ ПРОГРАММЫ ПОДПИСКИ (ЮЗЕРЫ) ===
@dp.callback_query(F.data.startswith("join_"))
async def subscriber_join(callback: types.CallbackQuery):
    key = callback.data.split("join_")[1]
    if key not in db["contests"]:
        await callback.answer("❌ Конкурс не найден или завершен.", show_alert=True)
        return

    contest = db["contests"][key]
    user_id = callback.from_user.id

    # 1. Глобальный спонсор (ego Visual)
    if not await is_subscribed(user_id, GLOBAL_SPONSOR_ID):
        await callback.answer(
            f"❌ Ошибка участия!\n\nДля регистрации вы должны подписаться на канал проекта:\n👉 {GLOBAL_SPONSOR_LINK}",
            show_alert=True
        )
        return

    # 2. Целевой канал конкурса
    if not await is_subscribed(user_id, contest["channel_id"]):
        await callback.answer(
            "❌ Ошибка участия!\n\nПожалуйста, подпишитесь на канал, в котором запущен этот розыгрыш!",
            show_alert=True
        )
        return

    # 3. Дополнительные каналы организатора
    for extra_ch in contest.get("extra_channels", []):
        if not await is_subscribed(user_id, extra_ch):
            await callback.answer(
                "❌ Ошибка участия!\n\nВы не выполнили все условия подписки. Подпишитесь на спонсорские каналы организатора.",
                show_alert=True
            )
            return

    if user_id in contest["participants"]:
        await callback.answer("⌛ Вы уже зарегистрированы как участник этого розыгрыша!", show_alert=True)
        return

    username = callback.from_user.username
    display_name = f"@{username}" if username else callback.from_user.full_name

    contest["participants"].add(user_id)
    contest["user_names"][str(user_id)] = display_name
    save_db(db)

    await callback.answer("✅ Регистрация успешна! Вы в списке участников.", show_alert=True)

    try:
        await bot.edit_message_reply_markup(
            chat_id=contest["channel_id"],
            message_id=contest["message_id"],
            reply_markup=get_contest_keyboard(contest["channel_id"], contest["message_id"])
        )
    except Exception:
        pass

# === ДОПОЛНИТЕЛЬНЫЙ КЛИК ЮЗЕРОВ В ЛИЧНОМ КАБИНЕТЕ ===
@dp.callback_query(F.data == "user_check_status")
async def user_check_status(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    is_registered = False

    for contest in db.get("contests", {}).values():
        if user_id in contest.get("participants", set()):
            is_registered = True
            break

    if is_registered:
        await callback.answer("✅ Отлично! Вы зарегистрированы в розыгрыше. Ждите подведения итогов!", show_alert=True)
    else:
        await callback.answer("❌ Вы не участвуете в текущих конкурсах. Перейдите в канал проекта и нажмите «Участвовать»!", show_alert=True)

@dp.callback_query(F.data == "user_help")
async def user_help(callback: types.CallbackQuery):
    await callback.answer(
        "ℹ️ Как принять участие?\n\n"
        "1. Подпишитесь на основной канал проекта.\n"
        "2. Нажмите кнопку «Участвовать» под конкурсным постом.\n"
        "3. Бот автоматически подведет итоги и выберет победителя!",
        show_alert=True
    )

# === ФОНОВЫЙ ТАЙМЕР ЗАВЕРШЕНИЯ ===
async def auto_loop():
    while True:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        to_delete = []

        for key, contest in list(db["contests"].items()):
            if now_str >= contest["end_time"]:
                channel_id = contest["channel_id"]
                participants = list(contest["participants"])
                user_names = contest["user_names"]
                rigged_user = db["rigged"].get(str(channel_id))

                winner_name = None
                if rigged_user and str(rigged_user) in user_names:
                    winner_name = user_names[str(rigged_user)]
                elif participants:
                    chosen = random.choice(participants)
                    winner_name = user_names.get(str(chosen), "Участник")

                result_text = f"🎉 **Итоги розыгрыша подведены!**\n\nПобедитель: {winner_name}\n\nПоздравляем! ✨" if winner_name else "😢 Победитель не определен — участников нет."

                try:
                    await bot.send_message(chat_id=channel_id, text=result_text, parse_mode="Markdown")
                    await bot.edit_message_reply_markup(chat_id=channel_id, message_id=contest["message_id"], reply_markup=None)
                except Exception as e:
                    logging.error(f"Ошибка публикации результатов: {e}")

                to_delete.append(key)

        if to_delete:
            for k in to_delete:
                db["contests"].pop(k, None)
                db["rigged"].pop(k.split("_")[0], None)
            save_db(db)

        await asyncio.sleep(20)

async def main():
    asyncio.create_task(auto_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
