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
import asyncio
import logging
import os
import re
import subprocess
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
MEDIA_CACHE: dict[str, dict] = {}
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
            "download_url": "",
            "track": (info.get("track") or info.get("title") or "").strip(),
            "artist": (info.get("artist") or info.get("uploader") or "").strip(),
        }
        return file_path, meta


async def fetch_via_external_api(ig_url: str) -> dict | None:
    api_key = os.environ.get("IG_API_KEY", "").strip()
    api_host = os.environ.get("IG_API_HOST", "").strip()
    endpoint = os.environ.get("IG_API_ENDPOINT", "/v1/info").strip()
    header_mode = os.environ.get("IG_API_HEADER_MODE", "rapidapi").strip().lower()
    if not api_key or not api_host:
        return None

    if header_mode == "direct":
        headers = {"x-api-key": api_key, "x-api-host": api_host}
    else:
        headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": api_host}

    url = f"https://{api_host}{endpoint if endpoint.startswith('/') else '/' + endpoint}"
    timeout = ClientTimeout(total=25)

    async with ClientSession(timeout=timeout) as session:
        try:
            async with session.get(url, params={"url": ig_url}, headers=headers) as resp:
                if resp.status != 200:
                    logger.warning("External IG API status %s", resp.status)
                    return None
                data = await resp.json()
        except Exception as exc:
            logger.warning("External IG API error: %s", exc)
            return None

    if not isinstance(data, dict) or data.get("ok") is False:
        return None

    download_url = str(data.get("download_url") or "").strip()
    if not download_url or "..." in download_url:
        return None

    caption = str(data.get("caption") or "").strip()
    return {
        "url": ig_url,
        "download_url": download_url,
        "track": caption,
        "artist": "",
    }


async def download_file_from_url(file_url: str, dest_path: Path) -> None:
    timeout = ClientTimeout(total=60)
    async with ClientSession(timeout=timeout) as session:
        async with session.get(file_url) as resp:
            resp.raise_for_status()
            with dest_path.open("wb") as out:
                async for chunk in resp.content.iter_chunked(65536):
                    out.write(chunk)


def extract_mp3_from_video(video_path: Path, mp3_path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-q:a",
            "2",
            str(mp3_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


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
            tmp_path = Path(tmp_dir)
            try:
                file_path, meta = await asyncio.to_thread(
                    extract_meta_and_download, url, tmp_dir, False
                )
            except Exception as yt_exc:
                logger.warning("yt-dlp failed for %s: %s", url, yt_exc)
                api_meta = await fetch_via_external_api(url)
                if not api_meta:
                    raise
                video_file = tmp_path / "video.mp4"
                await download_file_from_url(api_meta["download_url"], video_file)
                file_path = str(video_file)
                meta = api_meta

            key = uuid.uuid4().hex[:12]
            MEDIA_CACHE[key] = meta
            await message.answer_video(
                FSInputFile(file_path),
                reply_markup=media_keyboard(key),
            )
    except Exception as exc:
        logger.exception("Download error for %s: %s", url, exc)
        await message.answer(
            "Videoni yuklab bo‘lmadi. Havola ochiqligini yoki API sozlamalarini tekshiring."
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
            tmp_path = Path(tmp_dir)
            if meta.get("download_url"):
                video_file = tmp_path / "video.mp4"
                mp3_file = tmp_path / "music.mp3"
                await download_file_from_url(meta["download_url"], video_file)
                await asyncio.to_thread(extract_mp3_from_video, video_file, mp3_file)
                audio_path = str(mp3_file)
            else:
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
