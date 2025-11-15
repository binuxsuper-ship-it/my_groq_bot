import os
import re
import sqlite3
from dotenv import load_dotenv
from groq import Groq
from telegram import Update, BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    filters,
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler
)
import sys
import asyncio

STATUS_FILE = "status.txt"
OWNER_ID = 6763232019  # Telegram ID владельца

# -------------------
# Настройки
# -------------------
load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
groq_client = Groq(api_key=GROQ_API_KEY)

# -------------------
# База данных
# -------------------
DB_FILE = "chat_history.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            role TEXT,
            content TEXT
        )
    """)
    conn.commit()
    conn.close()

def save_message(user_id, role, content, username=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO messages (user_id, username, role, content) VALUES (?, ?, ?, ?)",
        (user_id, username, role, content)
    )
    conn.commit()
    conn.close()

def get_chat_history(user_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT role, content FROM messages WHERE user_id=? ORDER BY id ASC", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"role": r[0], "content": r[1]} for r in rows]

def delete_history(user_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM messages WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()

def get_all_users_with_username():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT user_id, username FROM messages")
    result = [{"user_id": row[0], "username": row[1] or ""} for row in cursor.fetchall()]
    conn.close()
    return result

# -------------------
# Статус бота
# -------------------
def write_status_file(status: str):
    with open(STATUS_FILE, "w") as f:
        f.write(status)

def get_status():
    if not os.path.exists(STATUS_FILE):
        return "offline"
    with open(STATUS_FILE, "r") as f:
        return f.read().strip()

async def notify_all_users(app, message: str):
    for uid in get_all_users_with_username():
        try:
            await app.bot.send_message(chat_id=uid['user_id'], text=message)
        except Exception as e:
            print(f"Ошибка уведомления {uid['user_id']}: {e}")

async def set_status_online(app):
    write_status_file("online")
    await notify_all_users(app, "✅ Доступ к FreeGpt открыт Владельцем!")

async def set_status_offline(app):
    write_status_file("offline")
    await notify_all_users(app, "⚠️ Доступ к FreeGpt временно закрыт Владельцем!")

# -------------------
# Очистка GPT текста
# -------------------
def clean_gpt_text(text: str) -> str:
    text = re.sub(r"\\\[.*?\\\]", "", text, flags=re.DOTALL)
    text = re.sub(r"\\\(.*?\\\)", "", text, flags=re.DOTALL)
    text = re.sub(r"[*_~`|]", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return text

# -------------------
# Обработчики команд
# -------------------
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Бот запущен.\n"
        "Для владельца доступно /ownermenu\n"
        "Обычные пользователи могут писать сообщения и использовать /reset"
    )

async def reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    delete_history(user_id)
    await update.message.reply_text("История переписки очищена ✅")

# -------------------
# Обработка сообщений пользователей
# -------------------
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    username = update.message.from_user.username
    user_text = update.message.text

    if get_status() == "offline":
        await update.message.reply_text("⚠️ Доступ к FreeGpt временно закрыт Владельцем!")
        return

    # Улучшенный system prompt
    if not get_chat_history(user_id):
        system_msg = """
Ты ассистент FreeGpt.
1. Отвечай на вопросы максимально понятно и подробно.
2. Не используй формулы, LaTeX, таблицы или код.
3. Математические задачи решай текстом пошагово.
4. Никогда не отказывайся отвечать без веской причины.
"""
        save_message(user_id, "system", system_msg, username)

    save_message(user_id, "user", user_text, username)
    history = get_chat_history(user_id)

    completion = groq_client.chat.completions.create(
        model="openai/gpt-oss-20b",
        messages=history
    )

    answer = clean_gpt_text(completion.choices[0].message.content)
    save_message(user_id, "assistant", answer, username)

    chunks = [answer[i:i+4000] for i in range(0, len(answer), 4000)]
    for chunk in chunks:
        await update.message.reply_text(chunk)

# -------------------
# Владелец: меню с кнопками
# -------------------
async def ownermenu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.from_user.id != OWNER_ID:
        await update.message.reply_text("❌ Только владелец может использовать это меню.")
        return

    keyboard = [
        [InlineKeyboardButton("👥 Просмотр всех пользователей", callback_data="view_users")],
        [InlineKeyboardButton("🛑 Закрыть бот", callback_data="close_bot")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Меню владельца:", reply_markup=reply_markup)

async def ownermenu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.from_user.id != OWNER_ID:
        await query.edit_message_text("❌ Только владелец может использовать это меню.")
        return

    if query.data == "view_users":
        users = get_all_users_with_username()
        if not users:
            await query.edit_message_text("Нет пользователей с сообщениями.")
            return

        keyboard = []
        for u in users:
            if u['username']:
                label = f"{u['user_id']} / @{u['username']}"
            else:
                label = f"{u['user_id']}"
            keyboard.append([InlineKeyboardButton(label, callback_data=f"user_{u['user_id']}")])

        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text("Выберите пользователя для просмотра переписки:", reply_markup=reply_markup)

    elif query.data == "close_bot":
        await query.edit_message_text("Бот отключается. Рассылаем уведомления всем пользователям...")
        await set_status_offline(context.application)
        print("Бот остановлен владельцем через меню.")
        sys.exit(0)

    elif query.data.startswith("user_"):
        user_id = int(query.data.split("_")[1])
        history = get_chat_history(user_id)
        if not history:
            await query.edit_message_text(f"Пользователь {user_id} не писал сообщений.")
            return

        full_text = ""
        for msg in history:
            full_text += f"{msg['role'].capitalize()}: {msg['content']}\n\n"

        chunks = [full_text[i:i+4000] for i in range(0, len(full_text), 4000)]
        for idx, chunk in enumerate(chunks):
            if idx == 0:
                await query.edit_message_text(f"История пользователя {user_id}:\n\n{chunk}")
            else:
                await context.bot.send_message(chat_id=OWNER_ID, text=chunk)

# -------------------
# Основной запуск
# -------------------
def main():
    init_db()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("reset", reset_command))
    app.add_handler(CommandHandler("ownermenu", ownermenu_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(ownermenu_callback))

    async def register_commands(app):
        await app.bot.set_my_commands([
            BotCommand("start", "Приветствие"),
            BotCommand("reset", "Очистить историю переписки"),
            BotCommand("ownermenu", "Владелец: меню управления ботом")
        ])
    app.post_init = register_commands

    loop.run_until_complete(set_status_online(app))
    print("Бот запущен. Владельцу доступно меню /ownermenu.")

    app.run_polling()

if __name__ == "__main__":
    main()

