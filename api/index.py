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
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from telegram.constants import ParseMode
from reportlab.pdfgen import canvas
import qrcode
from PIL import Image

# 1. SETUP & CONFIGURATION
load_dotenv()

# Logging (Vercel uses Stream logs)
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
    headers={"User-Agent": "SmartUtilityBot/2.5"}
)

# State Management
pdf_sessions = {}

# Broad URL Detection (Matches any http/https link)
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

    paths = [
        os.path.join(base_dir, "KHQR"),
        os.path.join(script_dir, "KHQR"),
        os.path.join(os.path.dirname(script_dir), "KHQR")
    ]

    for p in paths:
        if os.path.exists(p):
            return p
    return paths[0]


# 3. BOT HANDLERS
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    welcome_text = (
        "🤖 **SmartUtility v2.5 (Ultimate Edition)**\n\n"
        "1️⃣ **Currency**: Send any number (e.g., `500`) to convert CNY.\n"
        "2️⃣ **Rates**: `/rate` for live exchange rates.\n"
        "3️⃣ **KHQR**: `/[name]` (e.g., `/viseth`) to get a saved QR.\n"
        "4️⃣ **QR Maker**: `/qr [text/link]` to create a new QR.\n"
        "5️⃣ **Water**: `/water` to pick someone for a refill.\n"
        "6️⃣ **Images to PDF**: `/pdf` to start, then `/done` to finish.\n"
        "7️⃣ **Any Video/Photo**: Just paste the link! Supports IG, TikTok, FB, etc."
    )
    await update.message.reply_text(welcome_text, parse_mode=ParseMode.MARKDOWN)


async def process_video_download(update: Update, url: str):
    """Universal downloader logic using yt-dlp with improved Instagram photo support."""
    status = await update.message.reply_text("⏳ Detecting media... please wait.")
    file_path = None
    success = False

    # Relaxed format for better image/diverse media support
    ydl_opts = {
        'format': 'best',
        'outtmpl': '/tmp/%(title).50s.%(ext)s',
        'max_filesize': 45 * 1024 * 1024,
        'quiet': True,
        'no_warnings': True,
        'nocheckcertificate': True,
        'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
        'referer': 'https://www.instagram.com/',
    }

    try:
        def download_sync():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # Use download=True to actually fetch the file
                info = ydl.extract_info(url, download=True)

                # Check if it's a playlist/multi-post (Instagram Carousel)
                if 'entries' in info:
                    # For Vercel/Simple Bot, we just take the first entry to avoid timeout
                    info = info['entries'][0]

                return ydl.prepare_filename(info), info.get('ext', '').lower()

        file_path, extension = await asyncio.get_event_loop().run_in_executor(None, download_sync)

        if file_path and os.path.exists(file_path):
            with open(file_path, 'rb') as f:
                if extension in ['jpg', 'jpeg', 'png', 'webp']:
                    await update.message.reply_photo(photo=f, caption=f"📸 Done!\n🔗 {url}")
                elif extension == 'gif':
                    await update.message.reply_animation(animation=f, caption=f"🎞️ Done!\n🔗 {url}")
                else:
                    await update.message.reply_video(video=f, caption=f"✅ Done!\n🔗 {url}")

            success = True
            await status.delete()
    except Exception as e:
        logger.error(f"Universal DL Error for {url}: {e}")
        if not success:
            try:
                # Common issue with IG is age-gate or login requirement
                if "login" in str(e).lower():
                    await status.edit_text("❌ This Instagram link requires login. Try a public post.")
                else:
                    await status.edit_text("❌ Media not found or unsupported format/size (>45MB).")
            except:
                pass
    finally:
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except:
                pass


async def rate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rates = await get_rates()
    if rates:
        msg = f"📊 *Live Rates (1 CNY)*\n\n🇺🇸 `${rates['USD']:.4f}`\n🇰🇭 {rates['KHR']:,.0f} ៛"
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


async def qr_gen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args)
    if not text:
        return await update.message.reply_text("⚠️ Usage: `/qr [text/link]`")

    status = await update.message.reply_text("⏳ Generating QR Code...")
    try:
        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(text)
        qr.make(fit=True)

        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        buf.seek(0)

        await update.message.reply_photo(photo=buf, caption=f"✅ QR for: {text}")
        await status.delete()
    except Exception as e:
        logger.error(f"QR Error: {e}")
        await status.edit_text("❌ Error generating QR.")


async def water_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    khqr_path = get_khqr_path()
    if not os.path.exists(khqr_path):
        return await update.message.reply_text("❌ KHQR folder missing.")

    files = [f for f in os.listdir(khqr_path) if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
    if not files:
        return await update.message.reply_text("❌ No images in /KHQR.")

    winner_name = os.path.splitext(random.choice(files))[0].upper()
    messages = [
        f"💧 អស់ទឹកហើយ លើកទឹកផង *{winner_name}*",
        f"🚰 លើកទឹកមួយ ប្រយ័ត្នខូចម៉ាស៊ីន *{winner_name}*",
        f"🌊 ស្រេកទឹកណាស់ *{winner_name}* លើកទឹកមួយមក!",
        f"🏃‍♂️💨 Admin ឃ្លានទឹក! *{winner_name}* ប្រញាប់លើកទឹកបន្តិចមក"
    ]
    await update.message.reply_text(random.choice(messages), parse_mode=ParseMode.MARKDOWN)


async def exchange_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.split('@')[0].replace('/', '').strip()
    try:
        amount = float(text)
        rates = await get_rates()
        if not rates: return
        usd, khr = amount * rates['USD'], amount * rates['KHR']
        amount_pdd = amount * 1.03
        usd_pdd, khr_pdd = amount_pdd * rates['USD'], amount_pdd * rates['KHR']
        msg = (f"🇨🇳 {amount} *CNY* :\n🇺🇸 ${usd:.2f}\n🇰🇭 {khr:,.0f} ៛\n\n"
               f"+3% on PDD\n🇺🇸 ${usd_pdd:.2f}\n🇰🇭 {khr_pdd:,.0f} ៛")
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
    if uid not in pdf_sessions or not pdf_sessions[uid]:
        return await update.message.reply_text("⚠️ No photos.")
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
        await update.message.reply_text("❌ PDF Error.")
    finally:
        await status.delete()


async def auto_dl_wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
    links = re.findall(GENERAL_URL_REGEX, update.message.text)
    if links:
        await process_video_download(update, links[0])


# --- FastAPI & Webhook Setup ---
app = FastAPI()
application = Application.builder().token(TOKEN).build()

# Handler Registration
application.add_handler(CommandHandler("start", start_cmd))
application.add_handler(CommandHandler("rate", rate_cmd))
application.add_handler(CommandHandler("qr", qr_gen_cmd))
application.add_handler(CommandHandler("water", water_cmd))
application.add_handler(CommandHandler("pdf", pdf_start))
application.add_handler(CommandHandler("done", pdf_done))
application.add_handler(MessageHandler(filters.PHOTO, photo_handler))

# Order matters: Specific patterns first, general URL last
application.add_handler(MessageHandler(filters.Regex(r'^\/?\d+(?:\.\d+)?(?:@[\w_]+)?$'), exchange_handler))
application.add_handler(MessageHandler(filters.Regex(r'^\/[a-zA-Z0-9_\-]+(?:@[\w_]+)?$'), khqr_handler))
application.add_handler(MessageHandler(filters.Regex(GENERAL_URL_REGEX), auto_dl_wrapper))


@app.post("/")
async def webhook(request: Request):
    data = await request.json()
    async with application:
        update = Update.de_json(data, application.bot)
        await application.process_update(update)
    return {"status": "ok"}


@app.get("/favicon.ico")
@app.get("/favicon.png")
async def favicon():
    return Response(status_code=204)


@app.get("/")
def index():
    return {"status": "active"}