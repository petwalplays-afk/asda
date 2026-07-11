import logging
import re
import sqlite3
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

# Enable logging
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# CONFIGURATION
BOT_TOKEN = "8956496645:AAEuJdi9vZdDf-2eSNgkS3zUcKeyeMq73ig"
CHANNEL_ID = -1003440062202  

# --- DATABASE SETUP ---
def init_db():
    conn = sqlite3.connect("movies.db")
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS movies (
            message_id INTEGER PRIMARY KEY,
            caption TEXT,
            file_id TEXT,
            file_type TEXT,
            title TEXT,
            year TEXT,
            language TEXT,
            quality TEXT,
            size TEXT
        )
    """)
    conn.commit()
    conn.close()
    logger.info("Database initialized/verified successfully.")

def clean_text(text):
    if not text:
        return ""
    return re.sub(r'[^a-zA-Z0-9\s]', ' ', text.lower()).strip()

# --- INSTANCE METRICS CAPTION PARSER WITH AUTOMATIC CAPTION TAGGING ---
def parse_caption(caption, native_size_bytes=None, native_height=None):
    original_caption = caption if caption else ""
    first_line = original_caption.split("\n")[0].strip() if original_caption else "Unknown Movie"
    
    metadata = {
        "title": first_line,
        "year": "",
        "language": "Hindi",  
        "quality": "HDRip/WEBRip",
        "size": "N/A",
        "updated_caption": original_caption
    }
    
    # Calculate Human Readable Size
    size_str = "N/A"
    size_match = re.search(r'\b(\d+(?:\.\d+)?\s*(?:MB|GB|mb|gb|Mb|Gb))\b', original_caption)
    if size_match:
        size_str = size_match.group(1).upper()
    elif native_size_bytes:
        gb_size = native_size_bytes / (1024 * 1024 * 1024)
        if gb_size >= 1.0:
            size_str = f"{gb_size:.2f} GB"
        else:
            mb_size = native_size_bytes / (1024 * 1024)
            size_str = f"{mb_size:.2f} MB"
            
    metadata["size"] = size_str

    # Modify caption to dynamically prepend the size prefix at the very beginning
    if size_str != "N/A" and f"[{size_str}]" not in original_caption:
        metadata["updated_caption"] = f"📦 Size: [{size_str}]\n{original_caption}"

    # Extract Year
    year_match = re.search(r'\b(19\d\d|20\d\d)\b', original_caption)
    if year_match:
        metadata["year"] = year_match.group(1)

    # Extract Quality
    quality_patterns = r'(720p|1080p|2160p|4K|DS4K|BluRay|WEBRip|HDRip|x264|x265|HEVC|10bit)'
    found_qualities = re.findall(quality_patterns, original_caption, re.IGNORECASE)
    if found_qualities:
        metadata["quality"] = " ".join(sorted(list(set(found_qualities)), key=len, reverse=True)[:2]).upper()
    elif native_height:
        metadata["quality"] = f"{native_height}p WEBRip"

    # Extract Languages
    languages = []
    lower_caption = original_caption.lower()
    if "hindi" in lower_caption or "hin" in lower_caption: languages.append("Hindi")
    if "english" in lower_caption or "eng" in lower_caption: languages.append("English")
    if "kannada" in lower_caption or "kan" in lower_caption: languages.append("Kannada")
    if "tamil" in lower_caption or "tam" in lower_caption: languages.append("Tamil")
    if "telugu" in lower_caption or "tel" in lower_caption: languages.append("Telugu")
    if "malayalam" in lower_caption or "mal" in lower_caption: languages.append("Malayalam")
    
    if languages:
        metadata["language"] = " + ".join(languages)
    else:
        metadata["language"] = "Hindi"
        
    clean_title = re.split(r'\b(720p|1080p|20\d\d|by petwal|dual|dsnp)\b', metadata["title"], flags=re.IGNORECASE)[0]
    metadata["title"] = re.sub(r'[@{}[]()\-_\s]+', ' ', clean_title).strip()

    return metadata

# --- BACKGROUND DELETION JOBS WITH FIXED ARGS ---

# Fix: Handlers now extract information out of job.data context mapping perfectly
async def delete_standard_message_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.data["chat_id"]
    message_id = job.data["message_id"]
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        logger.info(f"Cleaned up standard message {message_id}")
    except Exception as e:
        logger.error(f"Standard delete bypass: {e}")

async def delete_movie_and_replace_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.data["chat_id"]
    message_id = job.data["message_id"]
    
    try:
        # 1. Delete the movie file message
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        logger.info(f"Successfully wiped out protected media asset file {message_id}")
        
        # 2. Post copyright replacement notification alert text entry
        replacement_text = (
            "⚠️ **Copyright Notice** ⚠️\n\n"
            "This message containing your requested movie has been deleted to avoid copyright issues.\n"
            "If you missed downloading it, please search for it and **request again**!"
        )
        alert_msg = await context.bot.send_message(chat_id=chat_id, text=replacement_text, parse_mode="Markdown")
        
        # 3. Queue clean up schedule for the alert text itself
        context.job_queue.run_once(
            delete_standard_message_job,
            when=120,
            data={"chat_id": chat_id, "message_id": alert_msg.message_id}
        )
        
    except Exception as e:
        logger.error(f"Error handling replacement pipeline for message {message_id}: {e}")

# --- BOT COMMANDS & ROUTING HANDLERS ---

# 1. Start Command Engine
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id

    if context.args:
        file_id_key = context.args[0]
        conn = sqlite3.connect("movies.db")
        cursor = conn.cursor()
        cursor.execute("SELECT file_id, file_type, title, language, quality, year, size, caption FROM movies WHERE message_id = ?", (file_id_key,))
        movie = cursor.fetchone()
        conn.close()

        if movie:
            try:
                file_id, file_type, title, lang, quality, year, size, stored_caption = movie
                
                warning_text = (
                    f"{stored_caption}\n\n"
                    f"⚠️ **CRITICAL WARNING:**\n"
                    f"Forward this file to your **Saved Messages** or another chat immediately! "
                    f"This file will self-destruct from this chat box in exactly **2 minutes (120s)** to protect the network from copyright issues."
                )
                
                if file_type == "video":
                    sent_msg = await update.message.reply_video(video=file_id, caption=warning_text, parse_mode="Markdown")
                elif file_type == "document":
                    sent_msg = await update.message.reply_document(document=file_id, caption=warning_text, parse_mode="Markdown")
                else:
                    sent_msg = await update.message.reply_text(warning_text, parse_mode="Markdown")

                # Fix: Passing structured dictionary maps inside the data attribute hook
                context.job_queue.run_once(
                    delete_movie_and_replace_job, 
                    when=120, 
                    data={"chat_id": chat_id, "message_id": sent_msg.message_id}
                )
                return 
                
            except Exception as e:
                logger.error(f"CRITICAL ERROR inside start execution logic: {e}", exc_info=True)
                error_msg = await update.message.reply_text(f"❌ System processing error: {e}")
                context.job_queue.run_once(
                    delete_standard_message_job, 
                    when=120, 
                    data={"chat_id": chat_id, "message_id": error_msg.message_id}
                )
                return
            
    welcome_text = (
        "✨ **Welcome to Petwal Extracts...** ✨\n\n"
        "🍿 Find your favorite movies inside our library instantly!\n\n"
        "👉 **Search Format:** Always type the **Movie Name first**, followed by the year/language if you want to filter down.\n"
        "📝 *Example:* `Avatar 2009` or `Vikram Hindi`"
    )
    welcome_msg = await update.message.reply_text(welcome_text, parse_mode="Markdown")
    
    # Fix: Correct data passing for scheduler
    context.job_queue.run_once(
        delete_standard_message_job, 
        when=120, 
        data={"chat_id": chat_id, "message_id": welcome_msg.message_id}
    )

# 2. Automated Channel Updates Listener
async def channel_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    post = update.channel_post
    if not post or post.chat_id != CHANNEL_ID:
        return
        
    caption = post.caption if post.caption else post.text
    file_id = None
    file_type = None
    native_size_bytes = None
    native_height = None

    if post.video:
        file_id = post.video.file_id
        file_type = "video"
        native_size_bytes = post.video.file_size
        native_height = post.video.height
    elif post.document:
        file_id = post.document.file_id
        file_type = "document"
        native_size_bytes = post.document.file_size

    if file_id:
        meta = parse_caption(caption, native_size_bytes=native_size_bytes, native_height=native_height)
        conn = sqlite3.connect("movies.db")
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO movies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (post.message_id, meta["updated_caption"], file_id, file_type, meta["title"], meta["year"], meta["language"], meta["quality"], meta["size"])
        )
        conn.commit()
        conn.close()
        logger.info(f"Successfully cached and updated caption: {meta['title']} [{meta['size']}]")

# 3. Strict Movie First Native Search Engine
async def search_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_query = update.message.text.strip()
    chat_id = update.effective_chat.id
    
    if user_query.startswith("/"):
        return

    cleaned_query = clean_text(user_query)
    query_words = cleaned_query.split()

    if not query_words:
        err_msg = await update.message.reply_text("Please enter a valid movie name!")
        context.job_queue.run_once(
            delete_standard_message_job, 
            when=120, 
            data={"chat_id": chat_id, "message_id": err_msg.message_id}
        )
        return

    first_word = query_words[0]
    conn = sqlite3.connect("movies.db")
    cursor = conn.cursor()
    
    sql = "SELECT message_id, title, year, language, size, quality FROM movies WHERE (title LIKE ? OR caption LIKE ?)"
    params = [f"{first_word}%", f"{first_word}%"] 

    if len(query_words) > 1:
        for extra_word in query_words[1:]:
            sql += " AND caption LIKE ?"
            params.append(f"%{extra_word}%")
        
    cursor.execute(sql, params)
    results = cursor.fetchall()
    conn.close()

    if not results:
        fail_msg = await update.message.reply_text("❌ No match found. Remember to type the **Movie Name first** (e.g., 'Avatar 2009')!")
        context.job_queue.run_once(
            delete_standard_message_job, 
            when=120, 
            data={"chat_id": chat_id, "message_id": fail_msg.message_id}
        )
        return

    keyboard = []
    for msg_id, title, year, lang, size, qual in results:
        year_str = f"({year})" if year else ""
        button_text = f"🎬 {title} {year_str} • {lang} • [{qual}] • {size}"
        
        bot_username = context.bot.username
        secure_url = f"https://t.me/{bot_username}?start={msg_id}"
        keyboard.append([InlineKeyboardButton(text=button_text, url=secure_url)])

    reply_markup = InlineKeyboardMarkup(keyboard)
    search_msg = await update.message.reply_text(
        "🔍 **Petwal Extracts Search Grid:**\nSelect your preferred version below:", 
        reply_markup=reply_markup, 
        parse_mode="Markdown"
    )
    
    # Fix: Scheduling deletion using data property maps
    context.job_queue.run_once(
        delete_standard_message_job, 
        when=120, 
        data={"chat_id": chat_id, "message_id": search_msg.message_id}
    )

def main():
    # Automatically creates movies.db on initialization phase
    init_db()
    
    custom_request = HTTPXRequest(connect_timeout=40.0, read_timeout=40.0)

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(custom_request)
        .get_updates_request(custom_request)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search_handler))
    application.add_handler(MessageHandler(filters.ChatType.CHANNEL, channel_post_handler))

    print("⚡ Petwal Extracts Ultimate Engine Initialized. Running jobs smoothly...")
    application.run_polling()

if __name__ == "__main__":
    main()