import os
import sys
import asyncio
import logging
from dotenv import load_dotenv
from telegram.ext import Application, CommandHandler, MessageHandler, filters

# Setup sys.path to recognize the 'api' directory as a package
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# Import the handler functions from api/index.py
try:
    from api import index
except ImportError as e:
    print(f"❌ Setup Error: {e}")
    sys.exit(1)

# Load configuration from .env
load_dotenv()

# Setup Logging for PC Monitoring
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("bot_runtime.log"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("SmartUtilityHost")


def register_all_handlers(application):
    """Registers handlers using functions imported from the api module."""
    application.add_handler(CommandHandler("start", index.start_cmd))
    application.add_handler(CommandHandler("rate", index.rate_cmd))
    application.add_handler(CommandHandler("qr", index.qr_gen_cmd))
    application.add_handler(CommandHandler("water", index.water_cmd))
    application.add_handler(CommandHandler("pdf", index.pdf_start))
    application.add_handler(CommandHandler("done", index.pdf_done))
    application.add_handler(MessageHandler(filters.PHOTO, index.photo_handler))
    application.add_handler(MessageHandler(filters.Regex(r'^\/?\d+(\.\d+)?$'), index.exchange_handler))
    application.add_handler(MessageHandler(filters.Regex(r'^\/[a-zA-Z_\-]+$'), index.khqr_handler))


async def run_host():
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN is missing in .env!")
        return

    # Build Application
    application = Application.builder().token(token).build()

    # Register all logic handlers
    register_all_handlers(application)

    logger.info("🚀 SmartUtility Bot started on PC (Polling Mode).")
    logger.info("Bot is now listening for messages...")

    # Initialize and start the bot
    await application.initialize()
    await application.start()

    # Start polling (clears old updates to start fresh)
    await application.updater.start_polling(drop_pending_updates=True)

    # Keep running forever
    try:
        while True:
            await asyncio.sleep(3600)  # Sleep for an hour and repeat
    except (KeyboardInterrupt, SystemExit):
        logger.info("🛑 Bot stopping...")
    finally:
        if application.updater.running:
            await application.updater.stop()
        await application.stop()
        await application.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(run_host())
    except KeyboardInterrupt:
        pass