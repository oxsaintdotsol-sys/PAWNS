"""Automated Telegram room access management (join-request verification & expiry revocation)."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

LOGGER = logging.getLogger("PAWNS.AccessManager")

ROOM_LABELS = {
    "academy": "PAWNS Academy",
    "crypto": "PAWNS Crypto Signals",
    "forex": "PAWNS Forex Signals",
}

SERVICE_TO_ROOMS: dict[str, list[str]] = {
    "academy": ["academy"],
    "signals_crypto": ["crypto"],
    "signals_forex": ["forex"],
    "signals_complete": ["crypto", "forex"],
    # Legacy service keys
    "crypto": ["crypto"],
    "forex_live": ["forex"],
    "forex_prop": ["forex"],
}

ROOM_TO_SERVICES: dict[str, set[str]] = {
    "academy": {"academy"},
    "crypto": {"signals_crypto", "signals_complete", "crypto"},
    "forex": {"signals_forex", "signals_complete", "forex_live", "forex_prop"},
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def rooms_for_service(service: str) -> list[str]:
    """Return the list of Telegram room keys granted by a given service key."""
    return list(SERVICE_TO_ROOMS.get(service, []))


async def get_room_chat_id(context: ContextTypes.DEFAULT_TYPE, room_key: str) -> int | None:
    """Resolve configured Telegram chat_id for a room from DB settings or env Settings."""
    db = context.application.bot_data["db"]
    settings = context.application.bot_data["settings"]

    fallback_map = {
        "academy": getattr(settings, "academy_chat_id", None),
        "crypto": getattr(settings, "crypto_signals_chat_id", None),
        "forex": getattr(settings, "forex_signals_chat_id", None),
    }
    fallback_val = fallback_map.get(room_key)
    raw = await db.get_setting(f"room_chat_id_{room_key}", str(fallback_val) if fallback_val else "")
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        LOGGER.warning("Invalid room chat_id for %s: %r", room_key, raw)
        return None


async def resolve_room_key_by_chat_id(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> str | None:
    """Find which logical PAWNS room corresponds to a Telegram chat_id."""
    for key in ("academy", "crypto", "forex"):
        configured = await get_room_chat_id(context, key)
        if configured is not None and configured == chat_id:
            return key
    return None


async def user_has_active_room_access(db: Any, telegram_id: int, room_key: str) -> bool:
    """Return True if the user currently holds active entitlement for the specified room."""
    now = _utc_now()
    if room_key == "academy":
        enrollment = await db.academy_enrollments.find_one(
            {"telegram_id": telegram_id, "status": "active"}
        )
        if enrollment:
            return True
        user_doc = await db.users.find_one({"telegram_id": telegram_id})
        if user_doc and (user_doc.get("academy") or {}).get("status") == "active":
            return True
        return False

    allowed_services = ROOM_TO_SERVICES.get(room_key, set())
    if not allowed_services:
        return False

    cursor = db.subscriptions.find({"telegram_id": telegram_id, "status": "active"})
    async for sub in cursor:
        expires_at = sub.get("expires_at")
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                continue
        rooms = sub.get("rooms") or []
        svc = sub.get("service", "")
        if room_key in rooms or svc in allowed_services:
            return True
    return False


async def create_room_join_link(
    bot: Any,
    chat_id: int,
    label: str = "PAWNS Member Access",
) -> str | None:
    """Create a join-request invite link so only DB-verified members are admitted."""
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=chat_id,
            name=label[:32],
            creates_join_request=True,
        )
        return getattr(invite, "invite_link", None)
    except TelegramError as exc:
        LOGGER.warning("Could not create chat invite link for chat %s: %s", chat_id, exc)
        return None


async def provision_room_links_for_service(
    context: ContextTypes.DEFAULT_TYPE,
    service: str,
    reference: str,
) -> dict[str, str]:
    """Generate join-request invite links for every configured Telegram room of a service.

    Returns a mapping of room_key -> invite_url for rooms that have a configured chat_id.
    """
    links: dict[str, str] = {}
    for room_key in rooms_for_service(service):
        chat_id = await get_room_chat_id(context, room_key)
        if chat_id is None:
            continue
        url = await create_room_join_link(
            context.bot,
            chat_id,
            label=f"PAWNS {room_key[:8]} {reference[-8:]}",
        )
        if url:
            links[room_key] = url
    return links


async def revoke_room_access(bot: Any, chat_id: int, user_id: int) -> tuple[bool, str]:
    """Remove a user from a private group/channel without permanently banning them.

    Uses ban_chat_member followed by unban_chat_member(only_if_banned=True) so the
    user can cleanly rejoin once they renew.
    """
    try:
        await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        try:
            await bot.unban_chat_member(chat_id=chat_id, user_id=user_id, only_if_banned=True)
        except TelegramError as unban_exc:
            LOGGER.debug("unban_chat_member notice for user %s in chat %s: %s", user_id, chat_id, unban_exc)
        return True, "removed"
    except TelegramError as exc:
        LOGGER.warning("Could not revoke room access for user %s in chat %s: %s", user_id, chat_id, exc)
        return False, str(exc)


async def handle_chat_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Automatically approve or decline Telegram join requests based on active DB entitlement."""
    req = update.chat_join_request
    if not req or not req.from_user:
        return

    chat_id = req.chat.id
    user = req.from_user
    db = context.application.bot_data["db"]
    room_key = await resolve_room_key_by_chat_id(context, chat_id)
    if room_key is None:
        # Not a managed PAWNS room; leave untouched
        return

    room_label = ROOM_LABELS.get(room_key, room_key.title())
    now = _utc_now()
    has_access = await user_has_active_room_access(db, user.id, room_key)

    if has_access:
        try:
            await context.bot.approve_chat_join_request(chat_id=chat_id, user_id=user.id)
            await db.audit.insert_one(
                {
                    "action": "room_join_approved",
                    "room": room_key,
                    "chat_id": chat_id,
                    "telegram_id": user.id,
                    "created_at": now,
                }
            )
            try:
                await context.bot.send_message(
                    chat_id=user.id,
                    text=(
                        f"✅ <b>Access Approved — {html.escape(room_label)}</b>\n\n"
                        "Your join request has been verified and approved. Welcome inside!"
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except TelegramError:
                pass
        except TelegramError as exc:
            LOGGER.warning("Failed to approve join request for %s in %s: %s", user.id, chat_id, exc)
    else:
        try:
            await context.bot.decline_chat_join_request(chat_id=chat_id, user_id=user.id)
            await db.audit.insert_one(
                {
                    "action": "room_join_declined",
                    "room": room_key,
                    "chat_id": chat_id,
                    "telegram_id": user.id,
                    "created_at": now,
                }
            )
            try:
                await context.bot.send_message(
                    chat_id=user.id,
                    text=(
                        f"🔒 <b>Join Request Declined — {html.escape(room_label)}</b>\n\n"
                        "An active PAWNS membership is required to enter this room.\n"
                        "Use /menu to enroll or renew your subscription, or /profile to check your status."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except TelegramError:
                pass
        except TelegramError as exc:
            LOGGER.warning("Failed to decline join request for %s in %s: %s", user.id, chat_id, exc)

