import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("reel_harbor_bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").strip().lstrip("@")
ADMIN_IDS = {
    int(x)
    for x in os.environ.get("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
USERS_FILE = Path(os.environ.get("USERS_FILE", "/tmp/users.json"))
PORT = int(os.environ.get("PORT", "10000"))

IG_API_URL = os.environ.get("IG_API_URL", "").strip()
IG_API_HOST = os.environ.get("IG_API_HOST", "").strip()
IG_API_KEY = os.environ.get("IG_API_KEY", "").strip()
IG_API_HEADER = os.environ.get("IG_API_HEADER", "x-rapidapi-key").strip() or "x-rapidapi-key"
IG_API_METHOD = os.environ.get("IG_API_METHOD", "GET").strip().upper()
IG_API_PARAM = os.environ.get("IG_API_PARAM", "url").strip() or "url"

USER_LANG: dict[int, str] = {}
MEDIA_CACHE: dict[str, dict] = {}

TEXTS = {
    "uz": {
        "start": (
            "Assalomu alaykum! Instagram Reels havolasini yuboring — videoni yuklab beraman.\n\n"
            "Buyruqlar:\n"
            "/start — Boshlash\n"
            "/help — Yordam\n"
            "/lang — Tilni almashtirish (UZ/EN)\n"
            "/support — Admin bilan bog‘lanish"
        ),
        "help": (
            "1. Ochiq Instagram Reels yoki post havolasini yuboring.\n"
            "2. Video ostidagi <b>Music</b> tugmasi bilan MP3/audio ajratasiz.\n"
            "3. <b>Lyrics</b> tugmasi bilan qo‘shiq matnini qidirasiz."
        ),
        "lang_set": "Til <b>O‘zbekcha (UZ)</b> ga o‘zgartirildi.",
        "support_missing": "Admin kontakt manzili hali sozlanmagan.",
        "support_ok": "Admin bilan bog‘lanish: @{admin}",
        "invalid_url": "Iltimos, to‘g‘ri Instagram Reels/post havolasini yuboring.",
        "downloading": "Yuklanmoqda, biroz kuting...",
        "download_failed": "Videoni yuklab bo‘lmadi. Server IP bloklangan bo‘lishi mumkin.",
        "btn_music": "Music",
        "btn_lyrics": "Lyrics",
        "audio_processing": "Audio ajratilyapti...",
        "audio_failed": "Audioni ajratib bo‘lmadi (ffmpeg yoki manba fayl xatosi).",
        "media_expired": "Kesh muddati tugagan. Havolani qayta yuboring.",
        "lyrics_loading": "Matn qidirilyapti...",
        "lyrics_not_found": "Qo‘shiq matni topilmadi.",
        "stats_text": "Jami foydalanuvchilar: <b>{total}</b>\nBugun faol (UTC): <b>{active_today}</b>",
    },
    "en": {
        "start": (
            "Welcome! Send an Instagram Reels link and I will download the video.\n\n"
            "Commands:\n"
            "/start — Start\n"
            "/help — Help\n"
            "/lang — Switch language (UZ/EN)\n"
            "/support — Contact admin"
        ),
        "help": (
            "1. Send a public Instagram Reels or post link.\n"
            "2. Use <b>Music</b> under the video to extract audio.\n"
            "3. Use <b>Lyrics</b> to search for song lyrics."
        ),
        "lang_set": "Language switched to <b>English (EN)</b>.",
        "support_missing": "Admin contact is not configured yet.",
        "support_ok": "Contact admin: @{admin}",
        "invalid_url": "Please send a valid Instagram Reels/post URL.",
        "downloading": "Downloading, please wait...",
        "download_failed": "Failed to download video. Server IP may be blocked.",
        "btn_music": "Music",
        "btn_lyrics": "Lyrics",
        "audio_processing": "Extracting audio...",
        "audio_failed": "Failed to extract audio.",
        "media_expired": "Cached item expired. Please send the link again.",
        "lyrics_loading": "Searching lyrics...",
        "lyrics_not_found": "Lyrics not found.",
        "stats_text": "Total users: <b>{total}</b>\nActive today (UTC): <b>{active_today}</b>",
    },
}

IG_URL_RE = re.compile(
    r"(https?://(?:www\.)?instagram\.com/(?:reel|reels|p|tv)/[A-Za-z0-9._-]+/?(?:\?[^\s]*)?)",
    re.I,
)


def get_lang(user_id: int) -> str:
    return USER_LANG.get(user_id, "uz")


def tr(user_id: int, key: str) -> str:
    return TEXTS.get(get_lang(user_id), TEXTS["uz"])[key]


def load_users() -> dict[str, list[str]]:
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_users(data: dict[str, list[str]]) -> None:
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps(data), encoding="utf-8")


def track_user(user_id: int | None) -> None:
    if not user_id:
        return
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data = load_users()
    key = str(user_id)
    dates = set(data.get(key, []))
    if today not in dates:
        dates.add(today)
        data[key] = sorted(dates)
        save_users(data)


def clean_url(raw_text: str) -> str | None:
    match = IG_URL_RE.search(raw_text or "")
    if not match:
        return None
    url = match.group(1).strip()
    parsed = urlparse(url)
    path = parsed.path if parsed.path.endswith("/") else parsed.path + "/"
    return f"https://www.instagram.com{path}"


def _extract_download_url(payload: object) -> tuple[str | None, str]:
    if isinstance(payload, dict):
        for key in ("download_url", "video_url", "url", "media_url", "hd_url", "sd_url"):
            val = payload.get(key)
            if isinstance(val, str) and val.startswith("http"):
                caption = str(payload.get("caption") or payload.get("title") or "")
                return val, caption
        for container_key in ("data", "result", "media"):
            sub = payload.get(container_key)
            if sub is not None:
                found, cap = _extract_download_url(sub)
                if found:
                    return found, cap
        medias = payload.get("medias") or payload.get("formats")
        if isinstance(medias, list):
            for item in medias:
                if isinstance(item, dict):
                    val = item.get("url") or item.get("download_url")
                    if isinstance(val, str) and val.startswith("http"):
                        return val, str(payload.get("caption") or payload.get("title") or "")
    elif isinstance(payload, list):
        for item in payload:
            found, cap = _extract_download_url(item)
            if found:
                return found, cap
    return None, ""


async def fetch_instagram_api(url: str) -> dict | None:
    logger.info(
        "IG API start url=%s method=%s param=%s",
        IG_API_URL or "<EMPTY>",
        IG_API_METHOD,
        IG_API_PARAM,
    )
    if not IG_API_URL:
        return None

    headers = {"Accept": "application/json"}
    if IG_API_KEY:
        headers[IG_API_HEADER] = IG_API_KEY
    if IG_API_HOST:
        headers["x-rapidapi-host"] = IG_API_HOST

    timeout = aiohttp.ClientTimeout(total=35)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if IG_API_METHOD == "POST":
                async with session.post(IG_API_URL, headers=headers, json={IG_API_PARAM: url}) as resp:
                    status = resp.status
                    text = await resp.text()
            else:
                async with session.get(IG_API_URL, headers=headers, params={IG_API_PARAM: url}) as resp:
                    status = resp.status
                    text = await resp.text()

        logger.info("IG API response status=%s", status)
        if status != 200:
            logger.warning("IG API non-200 body: %s", text[:300])
            return None

        data = json.loads(text)
        if isinstance(data, dict) and data.get("ok") is False:
            logger.warning("IG API ok=false body: %s", text[:300])
            return None

        download_url, caption = _extract_download_url(data)
        if not download_url:
            logger.warning(
                "IG API missing download_url in keys: %s",
                list(data.keys()) if isinstance(data, dict) else type(data),
            )
            return None

        return {
            "download_url": download_url,
            "caption": caption,
        }
    except Exception as exc:
        logger.warning("IG API error: %s", exc)
        return None


async def download_from_url(video_url: str, dest_path: Path) -> bool:
    timeout = aiohttp.ClientTimeout(total=120)
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(video_url) as resp:
                if resp.status != 200:
                    logger.warning("Direct video download status=%s", resp.status)
                    return False
                with dest_path.open("wb") as f:
                    async for chunk in resp.content.iter_chunked(65536):
                        f.write(chunk)
        return dest_path.exists() and dest_path.stat().st_size > 1024
    except Exception as exc:
        logger.warning("Direct video download error: %s", exc)
        return False


def _ytdlp_download(url: str, out_tmpl: str) -> tuple[bool, str]:
    try:
        import yt_dlp
    except ImportError:
        return False, ""

    ydl_opts = {
        "outtmpl": out_tmpl,
        "format": "mp4/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = str((info or {}).get("title") or "")
            return True, title
    except Exception as exc:
        logger.warning("yt-dlp error: %s", exc)
        return False, ""


async def extract_mp3(video_path: Path, mp3_path: Path) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-q:a",
        "3",
        str(mp3_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    code = await proc.wait()
    return code == 0 and mp3_path.exists() and mp3_path.stat().st_size > 1024


async def search_lyrics(query: str) -> str | None:
    q = (query or "").strip()
    if not q:
        return None
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get("https://lrclib.net/api/search", params={"q": q}) as resp:
                if resp.status != 200:
                    return None
                items = await resp.json(content_type=None)
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            plain = (item.get("plainLyrics") or "").strip()
            if plain:
                title = item.get("trackName") or q
                artist = item.get("artistName") or ""
                header = f"<b>{title}</b>" + (f" — {artist}" if artist else "")
                return f"{header}\n\n{plain[:3500]}"
    except Exception as exc:
        logger.warning("lrclib error: %s", exc)
    return None


def media_keyboard(cache_id: str, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=tr(user_id, "btn_music"), callback_data=f"music:{cache_id}"),
                InlineKeyboardButton(text=tr(user_id, "btn_lyrics"), callback_data=f"lyrics:{cache_id}"),
            ]
        ]
    )


router = Router()


@router.message.outer_middleware()
async def track_message_user(handler, event: Message, data: dict):
    track_user(event.from_user.id if event.from_user else None)
    return await handler(event, data)


@router.callback_query.outer_middleware()
async def track_callback_user(handler, event: CallbackQuery, data: dict):
    track_user(event.from_user.id if event.from_user else None)
    return await handler(event, data)


@router.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(tr(message.from_user.id, "start"))


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(tr(message.from_user.id, "help"), parse_mode="HTML")


@router.message(Command("lang"))
async def cmd_lang(message: Message):
    uid = message.from_user.id
    current = get_lang(uid)
    USER_LANG[uid] = "en" if current == "uz" else "uz"
    await message.answer(tr(uid, "lang_set"), parse_mode="HTML")


@router.message(Command("support"))
async def cmd_support(message: Message):
    uid = message.from_user.id
    if not ADMIN_USERNAME:
        await message.answer(tr(uid, "support_missing"))
        return
    await message.answer(tr(uid, "support_ok").format(admin=ADMIN_USERNAME))


@router.message(Command("stats"))
async def cmd_stats(message: Message):
    uid = message.from_user.id
    if ADMIN_IDS and uid not in ADMIN_IDS:
        return

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    users_data = load_users()
    total = len(users_data)
    active_today = sum(1 for dates in users_data.values() if today in dates)
    await message.answer(
        tr(uid, "stats_text").format(total=total, active_today=active_today),
        parse_mode="HTML",
    )


@router.message(F.text)
async def handle_link(message: Message):
    uid = message.from_user.id
    url = clean_url(message.text or "")
    if not url:
        await message.answer(tr(uid, "invalid_url"))
        return

    status_msg = await message.answer(tr(uid, "downloading"))
    tmp_dir = Path(tempfile.mkdtemp(prefix="rh_"))
    video_path = tmp_dir / "video.mp4"
    caption = ""
    downloaded = False

    api_info = await fetch_instagram_api(url)
    if api_info:
        caption = api_info.get("caption") or ""
        downloaded = await download_from_url(api_info["download_url"], video_path)

    if not downloaded:
        ok, ytdlp_title = await asyncio.to_thread(_ytdlp_download, url, str(tmp_dir / "yt.%(ext)s"))
        if ok:
            found = list(tmp_dir.glob("yt.*"))
            if found:
                video_path = found[0]
                caption = caption or ytdlp_title
                downloaded = True

    if not downloaded or not video_path.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
        await status_msg.edit_text(tr(uid, "download_failed"))
        return

    cache_id = f"{uid}_{message.message_id}"
    MEDIA_CACHE[cache_id] = {
        "video_path": str(video_path),
        "tmp_dir": str(tmp_dir),
        "caption": caption,
    }

    try:
        await message.answer_video(
            video=FSInputFile(video_path),
            caption=(caption[:900] if caption else None),
            reply_markup=media_keyboard(cache_id, uid),
        )
        await status_msg.delete()
    except Exception as exc:
        logger.warning("send_video error: %s", exc)
        await status_msg.edit_text(tr(uid, "download_failed"))


@router.callback_query(F.data.startswith("music:"))
async def cb_music(callback: CallbackQuery):
    uid = callback.from_user.id
    cache_id = callback.data.split(":", 1)[1]
    entry = MEDIA_CACHE.get(cache_id)
    if not entry or not Path(entry["video_path"]).exists():
        await callback.answer(tr(uid, "media_expired"), show_alert=True)
        return

    await callback.answer(tr(uid, "audio_processing"))
    video_path = Path(entry["video_path"])
    mp3_path = video_path.parent / "audio.mp3"
    ok = await extract_mp3(video_path, mp3_path)
    if not ok:
        await callback.message.answer(tr(uid, "audio_failed"))
        return

    await callback.message.answer_audio(
        audio=FSInputFile(mp3_path),
        title=(entry.get("caption") or "Reel Audio")[:64],
    )


@router.callback_query(F.data.startswith("lyrics:"))
async def cb_lyrics(callback: CallbackQuery):
    uid = callback.from_user.id
    cache_id = callback.data.split(":", 1)[1]
    entry = MEDIA_CACHE.get(cache_id)
    if not entry:
        await callback.answer(tr(uid, "media_expired"), show_alert=True)
        return

    await callback.answer(tr(uid, "lyrics_loading"))
    lyrics = await search_lyrics(entry.get("caption") or "")
    if not lyrics:
        await callback.message.answer(tr(uid, "lyrics_not_found"))
        return

    await callback.message.answer(lyrics, parse_mode="HTML")


async def start_health_server() -> web.AppRunner:
    app = web.Application()

    async def health(_request):
        return web.Response(text="OK")

    app.router.add_get("/", health)
    app.router.add_get("/health", health)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("Health server listening on 0.0.0.0:%s", PORT)
    return runner


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing")

    runner = await start_health_server()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
