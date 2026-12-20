import asyncio
import os
import re
import tempfile

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import FSInputFile, Message
import yt_dlp

TOKEN = os.getenv("BOT_TOKEN")
dp = Dispatcher()

IG_REGEX = re.compile(r"https?://(www\.)?instagram\.com/(reel|reels|p|tv)/[^\s]+")


def download_ig_video(url: str, output_dir: str) -> str:
    ydl_opts = {
        "outtmpl": os.path.join(output_dir, "%(id)s.%(ext)s"),
        "format": "mp4/best",
        "noplaylist": True,
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return ydl.prepare_filename(info)


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Salom! Instagram Reels yoki video havolasini yuboring, yuklab beraman."
    )


@dp.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Shunchaki ochiq (public) Instagram Reel yoki post havolasini tashlang."
    )


@dp.message(F.text)
async def handle_instagram_link(message: Message) -> None:
    match = IG_REGEX.search(message.text.strip())
    if not match:
        await message.answer("Iltimos, to‘g‘ri Instagram video havolasini yuboring.")
        return

    url = match.group(0)
    status_msg = await message.answer("Video yuklanmoqda, biroz kuting...")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = await asyncio.to_thread(download_ig_video, url, tmpdir)
            video = FSInputFile(file_path)
            await message.answer_video(video=video, caption="@reel_harbor_bot")
        await status_msg.delete()
    except Exception:
        await status_msg.edit_text(
            "Yuklab bo‘lmadi. Akkaunt yopiq (private) bo‘lishi yoki Instagram vaqtincha bloklagan bo‘lishi mumkin."
        )


async def main() -> None:
    if not TOKEN:
        raise ValueError("BOT_TOKEN muhit o'zgaruvchisi topilmadi!")
    bot = Bot(token=TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
    import asyncio
import os
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message
from aiohttp import web

TOKEN = os.environ["BOT_TOKEN"]
dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Welcome! Send an Instagram Reel, post, or video link — I’ll download it for you in a flash. "
        "(Xush kelibsiz! Instagram Reels, post yoki video havolasini yuboring — bir zumda yuklab beraman.)"
    )


async def start_health_server() -> None:
    app = web.Application()
    app.router.add_get("/", lambda request: web.Response(text="OK"))

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main() -> None:
    await start_health_server()
    bot = Bot(token=TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
    import json
from datetime import datetime, timezone
from pathlib import Path

USERS_FILE = Path("/tmp/users.json")


def touch_user(user_id: int) -> int:
    data = json.loads(USERS_FILE.read_text()) if USERS_FILE.exists() else {}
    data[str(user_id)] = datetime.now(timezone.utc).isoformat()
    USERS_FILE.write_text(json.dumps(data))
    return len(data)
   import asyncio
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
import yt_dlp

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("reel_harbor")

IG_REGEX = re.compile(r"https?://(www\.)?instagram\.com/(reel|reels|p|tv)/[^\s]+")
MEDIA_CACHE: dict[str, dict[str, str]] = {}
COOKIES_PATH = Path("/app/cookies.txt")


def media_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Music", callback_data=f"music:{key}"),
                InlineKeyboardButton(text="Lyrics", callback_data=f"lyrics:{key}"),
            ]
        ]
    )


def base_ydl_opts(output_dir: str, audio_only: bool) -> dict:
    opts: dict = {
        "outtmpl": os.path.join(output_dir, "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
            )
        },
    }
    if COOKIES_PATH.exists() and COOKIES_PATH.stat().st_size > 0:
        opts["cookiefile"] = str(COOKIES_PATH)

    if audio_only:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    else:
        opts["format"] = "mp4/bestvideo+bestaudio/best"
    return opts


def extract_meta_and_download(url: str, output_dir: str, audio_only: bool = False) -> tuple[str, dict]:
    ydl_opts = base_ydl_opts(output_dir, audio_only)
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = Path(ydl.prepare_filename(info))
        if audio_only:
            mp3_path = path.with_suffix(".mp3")
            file_path = str(mp3_path if mp3_path.exists() else path)
        else:
            mp4_path = path.with_suffix(".mp4")
            file_path = str(mp4_path if mp4_path.exists() else path)

        meta = {
            "url": url,
            "track": (info.get("track") or info.get("title") or "").strip(),
            "artist": (info.get("artist") or info.get("uploader") or "").strip(),
        }
        return file_path, meta


async def fetch_lyrics(track: str, artist: str) -> str | None:
    if not track and not artist:
        return None

    params = {"track_name": track}
    if artist:
        params["artist_name"] = artist

    timeout = ClientTimeout(total=12)
    async with ClientSession(timeout=timeout) as session:
        try:
            async with session.get("https://lrclib.net/api/search", params=params) as resp:
                if resp.status != 200:
                    return None
                items = await resp.json()
        except Exception:
            return None

    if not isinstance(items, list):
        return None

    for item in items:
        plain = item.get("plainLyrics")
        if plain and plain.strip():
            title = item.get("trackName") or track
            singer = item.get("artistName") or artist
            header = f"{singer} — {title}\n\n".strip()
            return f"{header}{plain.strip()}"

    return None


dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Welcome! Send an Instagram Reel, post, or video link — I’ll download it for you in a flash. "
        "(Xush kelibsiz! Instagram Reels, post yoki video havolasini yuboring — bir zumda yuklab beraman.)"
    )


@dp.message(F.text.regexp(IG_REGEX))
async def handle_ig_link(message: Message) -> None:
    match = IG_REGEX.search(message.text or "")
    if not match:
        return
    url = match.group(0)
    status = await message.answer("Yuklanmoqda...")
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path, meta = await asyncio.to_thread(extract_meta_and_download, url, tmp_dir, False)
            key = uuid.uuid4().hex[:12]
            MEDIA_CACHE[key] = meta
            await message.answer_video(
                FSInputFile(file_path),
                reply_markup=media_keyboard(key),
            )
    except Exception as exc:
        logger.exception("Download error for %s: %s", url, exc)
        await message.answer(
            "Videoni yuklab bo‘lmadi (Instagram format/cheklov). Havola ochiqligini tekshiring."
        )
    finally:
        try:
            await status.delete()
        except Exception:
            pass


@dp.callback_query(F.data.startswith("music:"))
async def handle_music_button(callback: CallbackQuery) -> None:
    key = callback.data.split(":", 1)[1]
    meta = MEDIA_CACHE.get(key)
    if not meta:
        await callback.answer("Havola eskirgan, qaytadan yuboring.", show_alert=True)
        return

    await callback.answer("Musiqa ajratilmoqda...")
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            audio_path, _ = await asyncio.to_thread(
                extract_meta_and_download, meta["url"], tmp_dir, True
            )
            await callback.message.answer_audio(FSInputFile(audio_path))
    except Exception:
        await callback.message.answer("Musiqani ajratib bo‘lmadi.")


@dp.callback_query(F.data.startswith("lyrics:"))
async def handle_lyrics_button(callback: CallbackQuery) -> None:
    key = callback.data.split(":", 1)[1]
    meta = MEDIA_CACHE.get(key)
    if not meta:
        await callback.answer("Havola eskirgan, qaytadan yuboring.", show_alert=True)
        return

    await callback.answer("So‘zlar qidirilmoqda...")
    lyrics = await fetch_lyrics(meta.get("track", ""), meta.get("artist", ""))
    if not lyrics:
        await callback.message.answer("Bu video uchun qo‘shiq so‘zi topilmadi.")
        return

    for i in range(0, len(lyrics), 3900):
        await callback.message.answer(lyrics[i : i + 3900])


async def start_health_server() -> None:
    app = web.Application()
    app.router.add_get("/", lambda request: web.Response(text="OK"))
    app.router.add_head("/", lambda request: web.Response(text="OK"))
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server listening on 0.0.0.0:%s", port)


async def run_bot() -> None:
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        logger.error("BOT_TOKEN is missing; health server stays up.")
        while True:
            await asyncio.sleep(3600)
    bot = Bot(token=token)
    await dp.start_polling(bot)


async def main() -> None:
    await start_health_server()
    await run_bot()


if __name__ == "__main__":
    asyncio.run(main()) 
