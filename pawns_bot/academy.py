"""PAWNS Academy ($30 Admission) onboarding and Student ID issuance."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, ConversationHandler

LOGGER = logging.getLogger("PAWNS.Academy")

ACADEMY_ADMISSION_FEE = Decimal("30")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def show_academy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display the PAWNS Academy screen (enrolled student card or direct payment CTA)."""
    bot_mod = _get_bot_helpers()
    await bot_mod.ensure_user(update, context)
    user = update.effective_user
    db = bot_mod.get_db(context)
    settings = bot_mod.get_settings(context)

    fee_str = await db.get_setting("fee_academy", str(getattr(settings, "fee_academy", ACADEMY_ADMISSION_FEE)))
    enrollment = await db.academy_enrollments.find_one({"telegram_id": user.id, "status": "active"})
    user_doc = await db.users.find_one({"telegram_id": user.id})
    student_id = (enrollment.get("student_id") if enrollment else None) or (user_doc.get("student_id") if user_doc else None)

    if enrollment or (user_doc and (user_doc.get("academy") or {}).get("status") == "active"):
        enrolled_at = (enrollment or {}).get("activated_at") or (user_doc.get("academy") or {}).get("enrolled_at")
        date_str = enrolled_at.strftime("%Y-%m-%d") if isinstance(enrolled_at, datetime) else "Active"
        text = (
            "🎓 <b>PAWNS ACADEMY — ENROLLED STUDENT</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Student Registration ID:</b> <code>{html.escape(str(student_id or 'Issued'))}</code>\n"
            "<b>Status:</b> <code>ACTIVE ✅</code>\n"
            f"<b>Enrolled On:</b> {html.escape(date_str)}"
        )
        buttons: list[list[InlineKeyboardButton]] = []
        room_link = (enrollment or {}).get("invite_link") or await bot_mod.get_link(context, "academy_room")
        if bot_mod.is_http_url(room_link):
            buttons.append([InlineKeyboardButton("🚀 Access PAWNS Academy Room", url=room_link)])
        buttons.append([InlineKeyboardButton("👤 View My Profile", callback_data="profile:view")])
        buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])
        await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))
        return

    text = (
        "🎓 <b>PAWNS ACADEMY</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Structured trading education, mentorship, and community access.\n\n"
        f"• <b>Admission Fee:</b> <b>${html.escape(str(fee_str))}</b> (one-time)\n"
        "• <b>Payment Methods:</b> Crypto (USDT / BingX Internal) or Naira Bank Transfer\n"
        "• <b>Unique Student ID:</b> Automatically generated upon admission confirmation"
    )

    buttons = [
        [InlineKeyboardButton(f"🎓 Enroll in PAWNS Academy (${fee_str})", callback_data="academy:enroll", style="success")],
        [InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")],
    ]
    await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def academy_enroll_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point into the unified payment flow for PAWNS Academy (Crypto or Naira)."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()
    user = update.effective_user

    payment_info = await bot_mod.get_service_payment_info(context, "academy")
    context.user_data["registration"] = {
        "service": "academy",
        "full_name": user.full_name if user else "",
        "duration_key": "lifetime",
        "duration": "One-Time Admission",
        "track": "academy",
        "payment_info": payment_info,
    }

    return await bot_mod.prompt_payment_method(update, context)


async def activate_academy_student(
    db: Any,
    telegram_id: int,
    full_name: str,
    username: str | None,
    payment_reference: str,
    invite_link: str | None = None,
    activated_by: int | str = "admin",
) -> dict[str, Any]:
    """Issue (or preserve) a unique Student Registration ID and activate Academy enrollment."""
    now = _utc_now()
    user_doc = await db.users.find_one({"telegram_id": telegram_id})
    student_id = (user_doc or {}).get("student_id")
    if not student_id:
        existing_enr = await db.academy_enrollments.find_one({"telegram_id": telegram_id})
        if existing_enr and existing_enr.get("student_id"):
            student_id = existing_enr["student_id"]
        else:
            student_id = await db.next_sequence_id("PWN-ACA", "academy_student_id", width=5)

    member_id = await db.ensure_member_id(telegram_id)

    enrollment_doc = {
        "student_id": student_id,
        "member_id": member_id,
        "telegram_id": telegram_id,
        "telegram_username": username,
        "full_name": full_name,
        "payment_reference": payment_reference,
        "status": "active",
        "invite_link": invite_link,
        "activated_by": activated_by,
        "activated_at": now,
        "updated_at": now,
    }
    await db.academy_enrollments.update_one(
        {"telegram_id": telegram_id},
        {"$set": enrollment_doc, "$setOnInsert": {"created_at": now}},
        upsert=True,
    )
    await db.users.update_one(
        {"telegram_id": telegram_id},
        {
            "$set": {
                "student_id": student_id,
                "member_id": member_id,
                "academy": {
                    "status": "active",
                    "student_id": student_id,
                    "enrolled_at": now,
                    "payment_reference": payment_reference,
                    "invite_link": invite_link,
                },
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return enrollment_doc
