"""
Kunlik xarajatlar uchun Telegram bot.
Ishga tushirish:  python bot.py
"""
import os
import time

# Server (Render) UTC vaqtda ishlaydi — botni Toshkent vaqtiga o'tkazamiz.
os.environ.setdefault("TZ", "Asia/Tashkent")
if hasattr(time, "tzset"):
    time.tzset()

import asyncio
import html
import io
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiohttp import web
from dotenv import load_dotenv
from openpyxl import Workbook
from openpyxl.styles import Font

import database as db

# ============================ Sozlamalar ============================

load_dotenv(Path(__file__).with_name(".env"))
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Botdan faqat shu ID egalari foydalana oladi (bo'sh bo'lsa — hamma)
ALLOWED_USERS = {int(x) for x in re.findall(r"\d+", os.getenv("ALLOWED_USERS", ""))}

router = Router()
if ALLOWED_USERS:
    router.message.filter(F.from_user.id.in_(ALLOWED_USERS))
    router.callback_query.filter(F.from_user.id.in_(ALLOWED_USERS))

# ============================ Menyu tugmalari ============================

BTN_ADD = "➕ Xarajat qo'shish"
BTN_TODAY = "📅 Bugun"
BTN_REPORT = "📊 Hisobotlar"
BTN_LAST = "🧾 Oxirgi yozuvlar"
BTN_CATS = "📂 Kategoriyalar"
BTN_HELP = "❓ Yordam"
MENU_BUTTONS = {BTN_ADD, BTN_TODAY, BTN_REPORT, BTN_LAST, BTN_CATS, BTN_HELP}

main_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_ADD)],
        [KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_REPORT)],
        [KeyboardButton(text=BTN_LAST), KeyboardButton(text=BTN_CATS)],
        [KeyboardButton(text=BTN_HELP)],
    ],
    resize_keyboard=True,
    input_field_placeholder="Masalan: 25000 taksi",
)


class AddExpense(StatesGroup):
    amount = State()


class NewCategory(StatesGroup):
    name = State()


# ============================ Yordamchi funksiyalar ============================

MONTHS = ["Yanvar", "Fevral", "Mart", "Aprel", "May", "Iyun",
          "Iyul", "Avgust", "Sentabr", "Oktabr", "Noyabr", "Dekabr"]
WEEKDAYS = ["Dush", "Sesh", "Chor", "Pay", "Juma", "Shan", "Yak"]

PERIODS = {
    "today": "Bugun",
    "yesterday": "Kecha",
    "week": "Shu hafta",
    "lastweek": "O'tgan hafta",
    "month": "Shu oy",
    "lastmonth": "O'tgan oy",
    "year": "Shu yil",
}


def money(n: int) -> str:
    return f"{int(n):,}".replace(",", " ") + " so'm"


def esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


AMOUNT_RE = re.compile(r"^\s*(\d[\d\s.,]*)\s*(k|ming|mln|m)?\b\s*(.*)$", re.IGNORECASE | re.DOTALL)


def parse_amount(text: str):
    """
    '25000'          -> (25000, '')
    '25 000 taksi'   -> (25000, 'taksi')
    '25k non'        -> (25000, 'non')
    '1.5 mln ijara'  -> (1500000, 'ijara')
    """
    m = AMOUNT_RE.match(text or "")
    if not m:
        return None
    raw, unit, note = m.group(1), (m.group(2) or "").lower(), m.group(3).strip()
    raw = re.sub(r"\s", "", raw)
    try:
        if unit:
            value = float(raw.replace(",", "."))
            value *= 1000 if unit in ("k", "ming") else 1_000_000
        else:
            value = float(re.sub(r"[.,]", "", raw))
    except ValueError:
        return None
    amount = int(round(value))
    if amount <= 0:
        return None
    return amount, note[:200]


def period_range(key: str):
    """Davr boshlanishi va tugashini qaytaradi: [start, end)"""
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    first_of_month = today.replace(day=1)
    if key == "today":
        return today, today + timedelta(days=1)
    if key == "yesterday":
        return today - timedelta(days=1), today
    if key == "week":
        return monday, monday + timedelta(days=7)
    if key == "lastweek":
        return monday - timedelta(days=7), monday
    if key == "month":
        next_month = (first_of_month + timedelta(days=32)).replace(day=1)
        return first_of_month, next_month
    if key == "lastmonth":
        prev_first = (first_of_month - timedelta(days=1)).replace(day=1)
        return prev_first, first_of_month
    if key == "year":
        start = today.replace(month=1, day=1)
        return start, start.replace(year=start.year + 1)
    raise ValueError(key)


def period_title(key: str, start: datetime, end: datetime) -> str:
    name = PERIODS[key]
    last_day = end - timedelta(days=1)
    if key in ("today", "yesterday"):
        return f"{name} — {start:%d.%m.%Y}"
    if key in ("month", "lastmonth"):
        return f"{name} — {MONTHS[start.month - 1]} {start.year}"
    if key == "year":
        return f"{name} — {start.year}"
    return f"{name} — {start:%d.%m} – {last_day:%d.%m.%Y}"


def bar(percent: float) -> str:
    filled = round(percent / 10)
    return "▰" * filled + "▱" * (10 - filled)


def fmt_dt(created_at: str) -> str:
    dt = datetime.strptime(created_at, db.DT_FORMAT)
    return f"{dt:%d.%m %H:%M}"


def categories_kb(user_id: int, prefix: str, back: str | None = None):
    kb = InlineKeyboardBuilder()
    for c in db.get_categories(user_id):
        kb.button(text=c["name"], callback_data=f"{prefix}:{c['id']}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ Orqaga" if back else "✖️ Bekor qilish",
                                callback_data=back or "cancel"))
    return kb.as_markup()


async def safe_edit(message: Message, text: str, reply_markup=None):
    """Xabarni tahrirlaydi; matn o'zgarmagan bo'lsa xato bermaydi."""
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


# ============================ /start, yordam, bekor qilish ============================

HELP_TEXT = (
    "<b>Qanday foydalaniladi?</b>\n\n"
    "1️⃣ <b>Tez kiritish:</b> shunchaki summani yozing:\n"
    "   <code>25000</code>\n"
    "   <code>25000 taksi</code>\n"
    "   <code>25k non</code>   (k = ming)\n"
    "   <code>1.5 mln ijara</code>\n"
    "   so'ng kategoriyani tanlaysiz.\n\n"
    "2️⃣ <b>➕ Xarajat qo'shish</b> — avval kategoriya, keyin summa.\n\n"
    "3️⃣ <b>📊 Hisobotlar</b> — kunlik, haftalik, oylik, yillik. "
    "Har birida hammasini yoki bitta kategoriyani tanlash mumkin, "
    "hamda Excel faylga yuklab olish mumkin.\n\n"
    "4️⃣ <b>🧾 Oxirgi yozuvlar</b> — xato kiritganini o'chirish.\n\n"
    "5️⃣ <b>📂 Kategoriyalar</b> — o'zingizning kategoriyangizni qo'shish yoki o'chirish.\n\n"
    "/cancel — joriy amalni bekor qilish"
)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.set_state(None)
    db.ensure_categories(message.from_user.id)
    await message.answer(
        f"Assalomu alaykum, {esc(message.from_user.first_name)}! 👋\n\n"
        "Men kunlik xarajatlaringizni hisoblab boraman.\n\n"
        f"{HELP_TEXT}\n\n"
        f"Sizning Telegram ID raqamingiz: <code>{message.from_user.id}</code>",
        reply_markup=main_kb,
    )


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message, state: FSMContext):
    await state.set_state(None)
    await message.answer(HELP_TEXT, reply_markup=main_kb)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.set_state(None)
    await message.answer("Bekor qilindi.", reply_markup=main_kb)


@router.callback_query(F.data == "cancel")
async def cb_cancel(call: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await safe_edit(call.message, "✖️ Bekor qilindi.")
    await call.answer()


# ============================ Xarajat qo'shish ============================

def local_time(message: Message) -> datetime:
    """Xabar yozilgan vaqt (kompyuter vaqt zonasida)."""
    return message.date.astimezone().replace(tzinfo=None)


async def save_expense(message: Message, user_id: int, category_id: int, amount: int, note: str,
                       when: datetime | None = None):
    cat = db.get_category(user_id, category_id)
    expense_id = db.add_expense(user_id, category_id, amount, note, when)
    start, end = period_range("today")
    today_total = db.sum_between(user_id, start, end)

    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ Xato — o'chirish", callback_data=f"del:{expense_id}")
    text = f"✅ <b>Saqlandi</b>\n\n{esc(cat['name'])}: <b>{money(amount)}</b>"
    if note:
        text += f"\n📝 {esc(note)}"
    text += f"\n\n📅 Bugun jami: <b>{money(today_total)}</b>"
    await message.answer(text, reply_markup=kb.as_markup())


@router.message(Command("add"))
@router.message(F.text == BTN_ADD)
async def add_start(message: Message, state: FSMContext):
    await state.set_state(None)
    await message.answer("Kategoriyani tanlang 👇",
                         reply_markup=categories_kb(message.from_user.id, "cat"))


@router.callback_query(F.data.startswith("cat:"))
async def add_pick_category(call: CallbackQuery, state: FSMContext):
    category_id = int(call.data.split(":")[1])
    cat = db.get_category(call.from_user.id, category_id)
    if not cat:
        await call.answer("Kategoriya topilmadi", show_alert=True)
        return
    await state.set_state(AddExpense.amount)
    await state.update_data(category_id=category_id)
    await safe_edit(
        call.message,
        f"<b>{esc(cat['name'])}</b> tanlandi.\n\n"
        "Endi summani yozing (xohlasangiz izoh bilan):\n"
        "<code>25000</code>  yoki  <code>25000 taksi</code>  yoki  <code>25k non</code>",
    )
    await call.answer()


# ============================ Menyu tugmalari (har qanday holatda ishlaydi) ============================

@router.message(Command("today"))
@router.message(F.text == BTN_TODAY)
async def show_today(message: Message, state: FSMContext):
    await state.set_state(None)
    text = build_report(message.from_user.id, "today", None)
    await message.answer(text, reply_markup=report_result_kb("today", "all"))


@router.message(Command("report"))
@router.message(F.text == BTN_REPORT)
async def show_report_menu(message: Message, state: FSMContext):
    await state.set_state(None)
    await message.answer("📊 Qaysi davr uchun hisobot kerak?", reply_markup=periods_kb())


@router.message(F.text == BTN_LAST)
async def show_last(message: Message, state: FSMContext):
    await state.set_state(None)
    text, kb = render_last(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == BTN_CATS)
async def show_categories(message: Message, state: FSMContext):
    await state.set_state(None)
    text, kb = render_categories(message.from_user.id)
    await message.answer(text, reply_markup=kb)


# ============================ Summani qabul qilish ============================

@router.message(AddExpense.amount, F.text)
async def add_amount(message: Message, state: FSMContext):
    parsed = parse_amount(message.text)
    if not parsed:
        await message.answer("❗️ Summani tushunmadim. Masalan: <code>25000</code> yoki <code>25000 taksi</code>")
        return
    data = await state.get_data()
    await state.set_state(None)
    amount, note = parsed
    await save_expense(message, message.from_user.id, data["category_id"], amount, note,
                       local_time(message))


@router.callback_query(F.data.startswith("del:"))
async def delete_from_saved(call: CallbackQuery):
    expense_id = int(call.data.split(":")[1])
    if db.delete_expense(call.from_user.id, expense_id):
        await safe_edit(call.message, f"<s>{call.message.html_text}</s>\n\n🗑 <i>O'chirildi</i>")
        await call.answer("O'chirildi")
    else:
        await call.answer("Bu yozuv allaqachon o'chirilgan", show_alert=True)


# ============================ Oxirgi yozuvlar ============================

def render_last(user_id: int):
    rows = db.last_expenses(user_id, 10)
    if not rows:
        return "Hali hech qanday yozuv yo'q.", None
    lines = ["🧾 <b>Oxirgi 10 ta yozuv</b>", "O'chirish uchun raqamini bosing.\n"]
    kb = InlineKeyboardBuilder()
    for i, r in enumerate(rows, 1):
        line = f"{i}. {fmt_dt(r['created_at'])} · {esc(r['name'])} · <b>{money(r['amount'])}</b>"
        if r["note"]:
            line += f" — <i>{esc(r['note'])}</i>"
        lines.append(line)
        kb.button(text=f"🗑 {i}", callback_data=f"ldel:{r['id']}")
    kb.adjust(5)
    return "\n".join(lines), kb.as_markup()


@router.callback_query(F.data.startswith("ldel:"))
async def delete_from_list(call: CallbackQuery):
    expense_id = int(call.data.split(":")[1])
    deleted = db.delete_expense(call.from_user.id, expense_id)
    text, kb = render_last(call.from_user.id)
    await safe_edit(call.message, text, reply_markup=kb)
    await call.answer("O'chirildi" if deleted else "Allaqachon o'chirilgan")


# ============================ Kategoriyalar ============================

def render_categories(user_id: int):
    cats = db.get_categories(user_id)
    text = "📂 <b>Kategoriyalaringiz</b>\n\n" + "\n".join(f"• {esc(c['name'])}" for c in cats)
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Yangi kategoriya", callback_data="newcat")
    kb.button(text="🗑 Kategoriyani o'chirish", callback_data="delcatmenu")
    kb.adjust(1)
    return text, kb.as_markup()


@router.callback_query(F.data == "catsmenu")
async def cb_categories(call: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    text, kb = render_categories(call.from_user.id)
    await safe_edit(call.message, text, reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "newcat")
async def new_category_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(NewCategory.name)
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Orqaga", callback_data="catsmenu")
    await safe_edit(
        call.message,
        "Yangi kategoriya nomini yozing.\nOldiga emoji qo'ysangiz chiroyli chiqadi, masalan:\n"
        "<code>🐱 Uy hayvonlari</code>\n<code>⛽️ Benzin</code>\n<code>🕌 Sadaqa</code>",
        reply_markup=kb.as_markup(),
    )
    await call.answer()


@router.message(NewCategory.name, F.text)
async def new_category_save(message: Message, state: FSMContext):
    name = " ".join(message.text.split())
    if not (1 <= len(name) <= 40):
        await message.answer("Nom 1 dan 40 tagacha belgidan iborat bo'lsin. Qayta yozing:")
        return
    await state.set_state(None)
    if db.add_category(message.from_user.id, name):
        await message.answer(f"✅ <b>{esc(name)}</b> kategoriyasi qo'shildi.", reply_markup=main_kb)
    else:
        await message.answer("Bunday kategoriya allaqachon bor.", reply_markup=main_kb)
    text, kb = render_categories(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "delcatmenu")
async def delete_category_menu(call: CallbackQuery):
    await safe_edit(
        call.message,
        "Qaysi kategoriyani o'chiramiz?\n"
        "<i>Eski xarajatlar hisobotlarda saqlanib qoladi.</i>",
        reply_markup=categories_kb(call.from_user.id, "delcat", back="catsmenu"),
    )
    await call.answer()


@router.callback_query(F.data.startswith("delcat:"))
async def delete_category(call: CallbackQuery):
    user_id = call.from_user.id
    if len(db.get_categories(user_id)) <= 1:
        await call.answer("Kamida bitta kategoriya qolishi kerak", show_alert=True)
        return
    category_id = int(call.data.split(":")[1])
    cat = db.get_category(user_id, category_id)
    db.deactivate_category(user_id, category_id)
    text, kb = render_categories(user_id)
    await safe_edit(call.message, text, reply_markup=kb)
    await call.answer(f"{cat['name']} o'chirildi" if cat else "O'chirildi")


# ============================ Hisobotlar ============================

def periods_kb():
    kb = InlineKeyboardBuilder()
    for key, name in PERIODS.items():
        kb.button(text=name, callback_data=f"rep:{key}")
    kb.adjust(2)
    return kb.as_markup()


def report_categories_kb(user_id: int, period: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Barcha kategoriyalar", callback_data=f"rc:{period}:all")
    for c in db.get_categories(user_id):
        kb.button(text=c["name"], callback_data=f"rc:{period}:{c['id']}")
    kb.adjust(1, 2)
    kb.row(InlineKeyboardButton(text="⬅️ Boshqa davr", callback_data="repmenu"))
    return kb.as_markup()


def report_result_kb(period: str, cat: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="📥 Excel faylga yuklab olish", callback_data=f"xl:{period}:{cat}")
    kb.button(text="🗂 Kategoriya tanlash", callback_data=f"rep:{period}")
    kb.button(text="📅 Boshqa davr", callback_data="repmenu")
    kb.adjust(1, 2)
    return kb.as_markup()


def build_report(user_id: int, period: str, category_id: int | None) -> str:
    start, end = period_range(period)
    title = period_title(period, start, end)
    total_days = (end - start).days
    days_passed = max(1, min((datetime.now() - start).days + 1, total_days))

    if category_id is None:
        rows = db.totals_by_category(user_id, start, end)
        if not rows:
            return f"📊 <b>{title}</b>\n\nBu davrda xarajat kiritilmagan."
        total = sum(r["total"] for r in rows)
        count = sum(r["cnt"] for r in rows)
        lines = [f"📊 <b>{title}</b>",
                 f"💰 Jami: <b>{money(total)}</b>  ({count} ta yozuv)", ""]
        for r in rows:
            pct = r["total"] * 100 / total
            lines.append(f"{esc(r['name'])}\n{bar(pct)} <b>{money(r['total'])}</b> · {pct:.0f}%")
        daily = db.daily_totals(user_id, start, end)
    else:
        cat = db.get_category(user_id, category_id)
        if not cat:
            return "Kategoriya topilmadi."
        items = db.expenses_between(user_id, start, end, category_id)
        if not items:
            return f"📊 <b>{title}</b>\n{esc(cat['name'])}\n\nBu davrda xarajat kiritilmagan."
        total = sum(i["amount"] for i in items)
        lines = [f"📊 <b>{title}</b>", f"🗂 {esc(cat['name'])}",
                 f"💰 Jami: <b>{money(total)}</b>  ({len(items)} ta yozuv)", ""]
        limit = 30
        for i in items[-limit:]:
            line = f"• {fmt_dt(i['created_at'])} — <b>{money(i['amount'])}</b>"
            if i["note"]:
                line += f" <i>{esc(i['note'])}</i>"
            lines.append(line)
        if len(items) > limit:
            lines.append(f"<i>... oldingi {len(items) - limit} ta yozuv Excel faylda</i>")
        daily = db.daily_totals(user_id, start, end, category_id)

    # Bir kundan uzun davrlar uchun qo'shimcha statistika
    if total_days > 1:
        lines.append("")
        lines.append(f"📈 Kunlik o'rtacha: <b>{money(total // days_passed)}</b>")
        if daily:
            top = max(daily, key=lambda d: d["total"])
            top_day = datetime.strptime(top["day"], "%Y-%m-%d")
            lines.append(f"🔝 Eng ko'p sarflangan kun: {top_day:%d.%m} — {money(top['total'])}")
        if total_days <= 7 and daily:
            lines.append("\n<b>Kunlar bo'yicha:</b>")
            for d in daily:
                day = datetime.strptime(d["day"], "%Y-%m-%d")
                lines.append(f"{WEEKDAYS[day.weekday()]}, {day:%d.%m}: {money(d['total'])}")

    # Telegram xabari 4096 belgidan oshmasligi kerak
    text = "\n".join(lines)
    return text if len(text) < 4000 else text[:3990] + "\n..."


@router.callback_query(F.data == "repmenu")
async def cb_report_menu(call: CallbackQuery):
    await safe_edit(call.message, "📊 Qaysi davr uchun hisobot kerak?", reply_markup=periods_kb())
    await call.answer()


@router.callback_query(F.data.startswith("rep:"))
async def cb_report_period(call: CallbackQuery):
    period = call.data.split(":")[1]
    start, end = period_range(period)
    await safe_edit(
        call.message,
        f"📊 <b>{period_title(period, start, end)}</b>\n\nQaysi kategoriya bo'yicha?",
        reply_markup=report_categories_kb(call.from_user.id, period),
    )
    await call.answer()


@router.callback_query(F.data.startswith("rc:"))
async def cb_report_show(call: CallbackQuery):
    _, period, cat = call.data.split(":")
    category_id = None if cat == "all" else int(cat)
    text = build_report(call.from_user.id, period, category_id)
    await safe_edit(call.message, text, reply_markup=report_result_kb(period, cat))
    await call.answer()


@router.callback_query(F.data.startswith("xl:"))
async def cb_export_excel(call: CallbackQuery):
    _, period, cat = call.data.split(":")
    category_id = None if cat == "all" else int(cat)
    start, end = period_range(period)
    items = db.expenses_between(call.from_user.id, start, end, category_id)
    if not items:
        await call.answer("Bu davrda yozuv yo'q", show_alert=True)
        return

    wb = Workbook()
    ws = wb.active
    ws.title = "Xarajatlar"
    ws.append(["Sana", "Vaqt", "Kategoriya", "Summa (so'm)", "Izoh"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for i in items:
        ws.append([i["created_at"][:10], i["created_at"][11:16], i["name"], i["amount"], i["note"] or ""])
    ws.append([])
    ws.append(["", "", "JAMI", sum(i["amount"] for i in items)])
    ws.cell(row=ws.max_row, column=3).font = Font(bold=True)
    ws.cell(row=ws.max_row, column=4).font = Font(bold=True)
    for col, width in zip("ABCDE", (12, 8, 26, 15, 40)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2, min_col=4, max_col=4):
        row[0].number_format = "#,##0"

    buf = io.BytesIO()
    wb.save(buf)
    filename = f"xarajatlar_{start:%Y-%m-%d}_{(end - timedelta(days=1)):%Y-%m-%d}.xlsx"
    await call.message.answer_document(
        BufferedInputFile(buf.getvalue(), filename=filename),
        caption=f"📥 {period_title(period, start, end)}",
    )
    await call.answer()


# ============================ Tez kiritish: "25000 taksi" ============================
# Bu handler eng oxirida turishi kerak — boshqa hech narsa mos kelmasa ishlaydi.

@router.message(StateFilter(None), F.text)
async def quick_add(message: Message, state: FSMContext):
    parsed = parse_amount(message.text)
    if not parsed:
        await message.answer(
            "Tushunmadim 🤔\nSummani yozing, masalan <code>25000 taksi</code>, yoki menyudan tanlang.",
            reply_markup=main_kb,
        )
        return
    amount, note = parsed
    sent = await message.answer(
        f"<b>{money(amount)}</b>" + (f" — <i>{esc(note)}</i>" if note else "")
        + "\n\nQaysi kategoriyaga yozamiz? 👇",
        reply_markup=categories_kb(message.from_user.id, "qcat"),
    )
    # Bir nechta summa ketma-ket yozilsa ham adashmasligi uchun xabar ID si bo'yicha saqlaymiz
    data = await state.get_data()
    pending = data.get("pending", {})
    pending[str(sent.message_id)] = [amount, note, local_time(message).isoformat()]
    await state.update_data(pending=pending)


@router.callback_query(F.data.startswith("qcat:"))
async def quick_pick_category(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    pending = data.get("pending", {})
    item = pending.pop(str(call.message.message_id), None)
    if not item:
        await call.answer("Bu so'rov eskirgan. Summani qayta yozing.", show_alert=True)
        return
    await state.update_data(pending=pending)
    category_id = int(call.data.split(":")[1])
    if not db.get_category(call.from_user.id, category_id):
        await call.answer("Kategoriya topilmadi", show_alert=True)
        return
    await call.message.delete()
    amount, note, when = item
    await save_expense(call.message, call.from_user.id, category_id, amount, note,
                       datetime.fromisoformat(when))
    await call.answer()


# ============================ Ishga tushirish ============================

async def main():
    if not BOT_TOKEN or ":" not in BOT_TOKEN:
        print("XATO: .env faylida BOT_TOKEN yozilmagan. Yo'riqnomani (README.md) qarang.")
        return
    db.init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.set_my_commands([
        BotCommand(command="start", description="Botni boshlash"),
        BotCommand(command="add", description="Xarajat qo'shish"),
        BotCommand(command="today", description="Bugungi xarajatlar"),
        BotCommand(command="report", description="Hisobotlar"),
        BotCommand(command="help", description="Yordam"),
        BotCommand(command="cancel", description="Bekor qilish"),
    ])
    await start_web_server()
    print("Bot ishga tushdi. To'xtatish uchun Ctrl+C bosing.")
    await dp.start_polling(bot)


async def start_web_server():
    """Render va UptimeRobot uchun kichik sahifa: "Bot ishlayapti".
    Render PORT beradi; kompyuterda (PORT yo'q) bu qism ishlamaydi."""
    port = os.getenv("PORT")
    if not port:
        return
    app = web.Application()
    app.router.add_get("/", lambda request: web.Response(text="Bot ishlayapti ✅"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    print(f"Veb-sahifa {port}-portda ochildi.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
