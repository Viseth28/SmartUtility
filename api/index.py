import os
import io
import httpx
import asyncio
import logging
import random
import yt_dlp
import re
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, MenuButtonCommands
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from telegram.constants import ParseMode
from reportlab.pdfgen import canvas
import qrcode
from PIL import Image

# 1. SETUP & CONFIGURATION
load_dotenv()

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger("SmartUtilityVercel")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# Performance: Connection Pooling
http_client = httpx.AsyncClient(
    timeout=httpx.Timeout(15.0, connect=5.0),
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    headers={"User-Agent": "SmartUtilityBot/2.8"}
)

# State Management
pdf_sessions = {}
# Restricted URL Detection (TikTok and Facebook only)
TIKTOK_FB_REGEX = r'(https?://(?:www\.)?(?:tiktok\.com|vt\.tiktok\.com|facebook\.com|fb\.watch|fb\.com)/[^\s]+)'
# General URL regex for the /mp3 command (which might still be used for YouTube)
GENERAL_URL_REGEX = r'(https?://[^\s]+)'


# 2. HELPER FUNCTIONS
async def get_rates():
    try:
        resp = await http_client.get("https://open.er-api.com/v6/latest/CNY")
        resp.raise_for_status()
        return resp.json().get("rates")
    except Exception as e:
        logger.error(f"Rate Error: {e}")
        return None


def get_khqr_path():
    """Vercel-specific pathing to find the KHQR folder."""
    base_dir = os.getcwd()
    script_dir = os.path.dirname(os.path.abspath(__file__))
    paths = [os.path.join(base_dir, "KHQR"), os.path.join(script_dir, "KHQR")]
    for p in paths:
        if os.path.exists(p): return p
    return paths[0]


# 3. BOT HANDLERS
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    welcome_text = (
        "🤖 **SmartUtility v2.8 (TikTok & FB Edition)**\n\n"
        "1️⃣ **Currency**: Send a number to convert CNY. Many numbers (e.g. 100 424 75) are summed first.\n"
        "2️⃣ **Rates**: `/rate` for live exchange rates.\n"
        "3️⃣ **KHQR**: `/[name]` (e.g., `/viseth`) for QR.\n"
        "4️⃣ **QR Maker**: `/qr [text]` to create a new QR.\n"
        "5️⃣ **Audio**: `/mp3 [link]` to download audio only.\n"
        "6️⃣ **Images to PDF**: `/pdf` to start session.\n"
        "7️⃣ **Auto-DL**: Paste a **TikTok** or **Facebook** link for auto-download!"
    )
    await update.message.reply_text(welcome_text, parse_mode=ParseMode.MARKDOWN)


async def process_media_download(update: Update, url: str, audio_only: bool = False):
    """Universal downloader logic using yt-dlp with optimized quality selection for Vercel."""
    label = "audio" if audio_only else "media"
    status = await update.message.reply_text(f"⏳ Processing {label}... please wait.")
    file_path = None
    success = False

    # Optimized yt-dlp options
    ydl_opts = {
        'outtmpl': '/tmp/%(title).50s.%(ext)s',
        'max_filesize': 50 * 1024 * 1024,  # 50MB Limit
        'quiet': True,
        'no_warnings': True,
        'nocheckcertificate': True,
        'noplaylist': True,
        'geo_bypass': True,
        'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    }

    if audio_only:
        # Prefer m4a as it's native and requires no merging (No FFmpeg on Vercel)
        ydl_opts.update({'format': 'bestaudio[ext=m4a]/bestaudio/best'})
    else:
        # Quality Logic:
        # 1. Try for best pre-merged MP4 (usually 720p, sometimes 1080p on some sites)
        # 2. Stay under the 50MB Telegram limit
        ydl_opts.update({'format': 'best[ext=mp4][height<=1080]/best[ext=mp4]/best'})

    try:
        def download_sync():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if 'entries' in info: info = info['entries'][0]
                return ydl.prepare_filename(info), info.get('ext', '').lower()

        file_path, ext = await asyncio.get_event_loop().run_in_executor(None, download_sync)

        if file_path and os.path.exists(file_path):
            size_mb = os.path.getsize(file_path) / (1024 * 1024)
            if size_mb > 50:
                os.remove(file_path)
                return await status.edit_text(
                    f"⚠️ {label.capitalize()} is {size_mb:.1f}MB. (Vercel/Telegram Limit: 50MB)")

            with open(file_path, 'rb') as f:
                if audio_only:
                    await update.message.reply_audio(audio=f, caption=f"🎵 Audio Extracted\n🔗 {url}")
                elif ext in ['jpg', 'jpeg', 'png', 'webp']:
                    await update.message.reply_photo(photo=f, caption=f"📸 Done!\n🔗 {url}")
                else:
                    await update.message.reply_video(video=f, caption=f"✅ Done!\n🔗 {url}")

            success = True
            try:
                await status.delete()
            except:
                pass

    except Exception as e:
        logger.error(f"DL Error: {e}")
        if not success:
            try:
                await status.edit_text("❌ Failed. Media may be too large, private, or timed out on Vercel.")
            except:
                pass
    finally:
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except:
                pass


async def mp3_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = " ".join(context.args)
    if not url:
        if update.message.reply_to_message and update.message.reply_to_message.text:
            links = re.findall(GENERAL_URL_REGEX, update.message.reply_to_message.text)
            if links: url = links[0]

    if not url:
        return await update.message.reply_text("⚠️ Usage: `/mp3 [link]`")

    await process_media_download(update, url, audio_only=True)


async def rate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rates = await get_rates()
    if rates:
        msg = f"📊 *Live Rates (1 CNY)*\n\n🇺🇸 `${rates['USD']:.4f}`\n🇰🇭 {rates['KHR']:,.0f} ៛"
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


async def qr_gen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args)
    if not text: return await update.message.reply_text("⚠️ Usage: `/qr [text]`")
    status = await update.message.reply_text("⏳ Generating...")
    qr = qrcode.make(text)
    buf = io.BytesIO()
    qr.save(buf, format='PNG')
    buf.seek(0)
    await update.message.reply_photo(photo=buf, caption=f"✅ QR for: {text}")
    await status.delete()



def _image_b64(mod_name, attr):
    # Load a sibling *_image.py module by file path (Vercel-safe)
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), mod_name + '.py')
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, attr)

WING_LINK = "https://wingmoney.app.link/glGsMPBfC8b"

async def wing_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Real KHQR card image + tappable deep-link button (opens Wing app directly)
    import base64
    buf = io.BytesIO(base64.b64decode(_image_b64('wing_image', 'WING_IMAGE_B64')))
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏦 Pay with Wing Bank", url=WING_LINK)]
    ])
    await update.message.reply_photo(
        photo=buf,
        caption=f"🏦 *Wing Bank — VISETH SOUS*\nTap the button to open Wing and pay:\n{WING_LINK}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)

ACLEDA_LINK = "https://acledabank.com.kh/acleda?payment_data=luz4E3fq&key=khqr"

async def acleda_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Real KHQR card image + tappable ACLEDA pay button
    import base64
    buf = io.BytesIO(base64.b64decode(_image_b64('acleda_image', 'ACLEDA_IMAGE_B64')))
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏦 Pay with ACLEDA Bank", url=ACLEDA_LINK)]
    ])
    await update.message.reply_photo(
        photo=buf,
        caption=f"🏦 *ACLEDA Bank — SOUS VISETH*\n067 *** 882 (៛ / $)\nTap the button to pay with ACLEDA:\n{ACLEDA_LINK}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)

ABA_LINK = "https://pay.ababank.com/oRF8/d86ntdbt"

async def aba_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Real KHQR card image + tappable ABA Pay button
    import base64
    buf = io.BytesIO(base64.b64decode(_image_b64('aba_image', 'ABA_IMAGE_B64')))
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏦 Pay with ABA Bank", url=ABA_LINK)]
    ])
    await update.message.reply_photo(
        photo=buf,
        caption=f"🏦 *ABA Bank — VISETH SOUS*\nTap the button to pay with ABA:\n{ABA_LINK}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)

KB_LINK = "https://pay.kbprasacbank.com.kh/jmvy2sl"

async def kb_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Real KHQR card image + tappable KB Prasac pay button
    import base64
    buf = io.BytesIO(base64.b64decode(_image_b64('kb_image', 'KB_IMAGE_B64')))
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏦 Pay with KB Prasac", url=KB_LINK)]
    ])
    await update.message.reply_photo(
        photo=buf,
        caption=f"🏦 *KB Prasac — SOUS VISETH*\nTap the button to pay with KB Prasac:\n{KB_LINK}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)

async def water_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    path = get_khqr_path()
    if not os.path.exists(path): return
    files = [f for f in os.listdir(path) if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
    if not files: return
    winner = os.path.splitext(random.choice(files))[0].upper()
    await update.message.reply_text(f"💧 លើកទឹកមួយបង *{winner}*!", parse_mode=ParseMode.MARKDOWN)


async def exchange_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.split('@')[0].replace('/', '').strip()
    try:
        # Sum multiple amounts: split on space/comma/+, after removing
        # thousand separators (1,000 -> 1000)
        cleaned = re.sub(r'(\d),(\d{3}\b)', r'\1\2', text)
        parts = [p for p in re.split(r'[\s,\+]+', cleaned) if p]
        amounts = [float(p) for p in parts]
        if not amounts: return
        amount = sum(amounts)
        rates = await get_rates()
        if not rates: return
        usd, khr = amount * rates['USD'], amount * rates['KHR']
        if len(amounts) > 1:
            breakdown = " + ".join(f"{a:g}" for a in amounts)
            head = f"🧮 {breakdown} = *{amount:g} CNY*\n"
        else:
            head = f"🇨🇳 {amount:g} *CNY* :\n"
        msg = (head + f"🇺🇸 ${usd:.2f}\n🇰🇭 {khr:,.0f} ៛\n\n"
               f"+3% on PDD\n🇺🇸 ${(amount * 1.03) * rates['USD']:.2f}\n🇰🇭 {(amount * 1.03) * rates['KHR']:,.0f} ៛")
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except:
        pass


async def khqr_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.split('@')[0].replace('/', '').lower().strip()
    path = get_khqr_path()
    for ext in ['.jpg', '.png', '.jpeg']:
        temp = os.path.join(path, f"{name}{ext}")
        if os.path.exists(temp):
            with open(temp, 'rb') as photo:
                return await update.message.reply_photo(photo=photo, caption=f"✅ KHQR: /{name}")


async def pdf_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pdf_sessions[update.effective_user.id] = []
    await update.message.reply_text("📄 PDF Mode ON. Send photos, then /done.")


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid in pdf_sessions:
        file = await update.message.photo[-1].get_file()
        pdf_sessions[uid].append(file.file_path)
        await update.message.reply_text(f"📸 Added ({len(pdf_sessions[uid])}).")


async def pdf_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid not in pdf_sessions or not pdf_sessions[uid]: return
    status = await update.message.reply_text("⏳ Processing...")
    output = io.BytesIO()
    c = canvas.Canvas(output)
    try:
        for url in pdf_sessions[uid]:
            img_data = await http_client.get(url)
            img = Image.open(io.BytesIO(img_data.content))
            c.setPageSize((img.width, img.height))
            c.drawInlineImage(img, 0, 0, width=img.width, height=img.height)
            c.showPage()
        c.save()
        output.seek(0)
        await update.message.reply_document(document=output, filename="Converted.pdf")
        pdf_sessions.pop(uid)
    except:
        pass
    finally:
        try:
            await status.delete()
        except:
            pass


async def auto_dl_wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text.startswith('/'): return
    # Only auto-download if link matches TikTok or Facebook
    links = re.findall(TIKTOK_FB_REGEX, update.message.text)
    if links: await process_media_download(update, links[0])


async def post_init(app_):
    # Register the ☰ command menu button
    await app_.bot.set_my_commands([
        BotCommand("wing", "Wing Bank KHQR + pay link"),
        BotCommand("aba", "ABA Bank KHQR + pay link"),
        BotCommand("acleda", "ACLEDA Bank KHQR + pay link"),
        BotCommand("kb", "KB Prasac KHQR + pay link"),
        BotCommand("rate", "Live CNY exchange rates"),
        BotCommand("qr", "Make a QR code from text"),
        BotCommand("mp3", "Download audio from a link"),
        BotCommand("pdf", "Start PDF mode (send photos)"),
        BotCommand("done", "Finish PDF"),
        BotCommand("water", "Random water payer"),
        BotCommand("start", "Help / feature list"),
    ])
    await app_.bot.set_chat_menu_button(menu_button=MenuButtonCommands())

# --- FastAPI & Webhook ---
app = FastAPI()
application = Application.builder().token(TOKEN).post_init(post_init).build()

application.add_handler(CommandHandler("start", start_cmd))
application.add_handler(CommandHandler("rate", rate_cmd))
application.add_handler(CommandHandler("qr", qr_gen_cmd))
application.add_handler(CommandHandler("water", water_cmd))
application.add_handler(CommandHandler("wing", wing_cmd))
application.add_handler(CommandHandler("acleda", acleda_cmd))
application.add_handler(CommandHandler("aba", aba_cmd))
application.add_handler(CommandHandler("kb", kb_cmd))
application.add_handler(CommandHandler("mp3", mp3_cmd))
application.add_handler(CommandHandler("pdf", pdf_start))
application.add_handler(CommandHandler("done", pdf_done))
application.add_handler(MessageHandler(filters.PHOTO, photo_handler))
application.add_handler(MessageHandler(filters.Regex(r'^\/?\d[\d\s\.,\+]*(?:@[\w_]+)?$'), exchange_handler))
application.add_handler(MessageHandler(filters.Regex(r'^\/[a-zA-Z0-9_\-]+(?:@[\w_]+)?$'), khqr_handler))
application.add_handler(MessageHandler(filters.Regex(TIKTOK_FB_REGEX), auto_dl_wrapper))


@app.post("/")
@app.post("/{full_path:path}")
async def webhook(request: Request):
    data = await request.json()
    async with application:
        update = Update.de_json(data, application.bot)
        await application.process_update(update)
    return {"status": "ok"}


@app.get("/favicon.ico")
@app.get("/favicon.png")
async def favicon(): return Response(status_code=204)


@app.get("/")
@app.get("/{full_path:path}")
def index(): return {"status": "active"}