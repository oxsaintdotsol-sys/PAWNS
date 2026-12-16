"""PAWNS Academy ($30 Admission) onboarding, Student ID issuance, and book disclosures."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, ConversationHandler

from pawns_bot.affiliate import get_user_affiliate_status, is_affiliate_satisfied

LOGGER = logging.getLogger("PAWNS.Academy")

ACADEMY_ADMISSION_FEE = Decimal("30")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def get_academy_books_link(context: ContextTypes.DEFAULT_TYPE) -> tuple[str, bool]:
    """Return (url, is_dedicated_store_link). Falls back to support URL if not configured."""
    bot_mod = _get_bot_helpers()
    books_url = await bot_mod.get_link(context, "academy_books")
    if bot_mod.is_http_url(books_url):
        return books_url, True
    support_url = await bot_mod.get_link(context, "support")
    return support_url, False


async def show_academy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display the PAWNS Academy screen (enrolled student card or onboarding CTA)."""
    bot_mod = _get_bot_helpers()
    await bot_mod.ensure_user(update, context)
    user = update.effective_user
    db = bot_mod.get_db(context)
    settings = bot_mod.get_settings(context)

    fee_str = await db.get_setting("fee_academy", str(getattr(settings, "fee_academy", ACADEMY_ADMISSION_FEE)))
    books_url, has_books_store = await get_academy_books_link(context)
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
            f"<b>Status:</b> <code>ACTIVE ✅</code>\n"
            f"<b>Enrolled On:</b> {html.escape(date_str)}\n\n"
            "📚 <b>Required Educational Books:</b>\n"
            "Remember that required PAWNS educational books are purchased separately using the button below."
        )
        buttons: list[list[InlineKeyboardButton]] = []
        room_link = (enrollment or {}).get("invite_link") or await bot_mod.get_link(context, "academy_room")
        if bot_mod.is_http_url(room_link):
            buttons.append([InlineKeyboardButton("🚀 Access PAWNS Academy Room", url=room_link)])
        if bot_mod.is_http_url(books_url):
            book_label = "📚 Purchase PAWNS Educational Books" if has_books_store else "📚 Order Educational Books (via Support)"
            buttons.append([InlineKeyboardButton(book_label, url=books_url)])
        buttons.append([InlineKeyboardButton("👤 View My Profile", callback_data="profile:view")])
        buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])
        await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))
        return

    aff_status = await get_user_affiliate_status(db, user.id, "academy")
    aff_ok = is_affiliate_satisfied(aff_status)
    aff_badge = {
        "verified": "✅ Verified",
        "waived": "✅ Waived",
        "pending": "⏳ Pending Admin Verification",
        "rejected": "❌ Rejected (Resubmit)",
        "unregistered": "⚪ Required Before Payment",
    }.get(aff_status, "⚪ Required")

    text = (
        "🎓 <b>PAWNS ACADEMY</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Structured trading education, mentorship, and community access.\n\n"
        f"• <b>Admission Fee:</b> <b>${html.escape(str(fee_str))}</b> (one-time)\n"
        "• <b>Unique Student ID:</b> Automatically generated upon admission confirmation\n"
        "• <b>Educational Books:</b> Required PAWNS educational books must be purchased <b>separately</b>\n"
        "• <b>Affiliate Registration:</b> Compulsory as part of onboarding "
        "(<i>no deposit or trading-volume requirement is imposed for educational access</i>)\n\n"
        f"<b>Your Affiliate Status:</b> {aff_badge}"
    )

    buttons = []
    if aff_ok:
        buttons.append([InlineKeyboardButton(f"🎓 Enroll in PAWNS Academy (${fee_str})", callback_data="academy:enroll", style="success")])
    elif aff_status == "pending":
        buttons.append([InlineKeyboardButton("⏳ Affiliate Proof Pending Verification", callback_data="aff:hub")])
        buttons.append([InlineKeyboardButton("🔄 Resubmit Affiliate Proof", callback_data="aff:start:academy")])
    else:
        buttons.append([InlineKeyboardButton("🔗 Step 1: Complete Affiliate Registration", callback_data="aff:start:academy", style="primary")])

    if bot_mod.is_http_url(books_url):
        book_label = "📚 View / Purchase Required Books" if has_books_store else "📚 Inquire About Required Books (Support)"
        buttons.append([InlineKeyboardButton(book_label, url=books_url)])
    buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])

    await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def academy_enroll_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Confirm affiliate eligibility, show separate books disclosure, and move into payment."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    db = bot_mod.get_db(context)

    aff_status = await get_user_affiliate_status(db, user.id, "academy")
    if not is_affiliate_satisfied(aff_status):
        await query.edit_message_text(
            "🔗 <b>Affiliate Registration Required First</b>\n\n"
            "Compulsory affiliate registration through our designated PAWNS referral link must be completed and confirmed before Academy admission.\n"
            "<i>(No deposit or trading-volume requirement applies to Academy access.)</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔗 Complete Affiliate Registration", callback_data="aff:start:academy")],
                    [InlineKeyboardButton("⬅️ Back to Academy", callback_data="service:academy")],
                ]
            ),
        )
        return ConversationHandler.END

    books_url, has_books_store = await get_academy_books_link(context)
    settings = bot_mod.get_settings(context)
    fee_str = await db.get_setting("fee_academy", str(getattr(settings, "fee_academy", ACADEMY_ADMISSION_FEE)))

    buttons: list[list[InlineKeyboardButton]] = []
    if bot_mod.is_http_url(books_url):
        lbl = "📚 Open PAWNS Books Store" if has_books_store else "📚 Contact Support for Books"
        buttons.append([InlineKeyboardButton(lbl, url=books_url)])
    buttons.append(
        [InlineKeyboardButton(f"✅ I Understand — Proceed to ${fee_str} Payment", callback_data="academy:books_ack", style="success")]
    )
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="service:academy")])

    await query.edit_message_text(
        "📚 <b>PAWNS ACADEMY — EDUCATIONAL BOOKS NOTICE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Before proceeding to your <b>${html.escape(str(fee_str))}</b> Academy admission payment, please note:\n\n"
        "1. The admission fee covers PAWNS Academy enrollment, unique Student Registration ID issuance, and Academy room access.\n"
        "2. <b>Required PAWNS educational books are NOT included</b> in the admission fee and must be purchased separately.\n"
        "3. Once your admission payment is confirmed by an administrator, your Student ID and Academy access will be activated automatically.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
        disable_web_page_preview=True,
    )
    return ConversationHandler.END


async def academy_books_ack_start_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point into the unified registration/payment conversation for PAWNS Academy."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    db = bot_mod.get_db(context)

    aff_status = await get_user_affiliate_status(db, user.id, "academy")
    if not is_affiliate_satisfied(aff_status):
        await query.edit_message_text(
            "🔗 Affiliate registration must be verified before Academy payment.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data="service:academy")]]),
        )
        return ConversationHandler.END

    payment_info = await bot_mod.get_service_payment_info(context, "academy")
    context.user_data["registration"] = {
        "service": "academy",
        "full_name": user.full_name if user else "",
        "duration_key": "lifetime",
        "duration": "One-Time Admission",
        "track": "academy",
        "books_acknowledged": True,
        "payment_info": payment_info,
        "payment_method": "crypto",
    }

    text, keyboard = bot_mod.render_crypto_payment_screen(payment_info, track="standard")
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    return bot_mod.PAYMENT_DETAILS


async def activate_academy_student(
    db: Any,
    telegram_id: int,
    full_name: str,
    username: str | None,
    payment_reference: str,
    invite_link: str | None = None,
    books_acknowledged: bool = True,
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
        "books_acknowledged": books_acknowledged,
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
                    "books_acknowledged": books_acknowledged,
                    "invite_link": invite_link,
                },
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return enrollment_doc

