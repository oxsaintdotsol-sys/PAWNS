"""Unified admin-confirmed Affiliate Registration system for PAWNS."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes, ConversationHandler

LOGGER = logging.getLogger("PAWNS.Affiliate")

# Conversation state (non-overlapping range: 70-79)
(AFFILIATE_PROOF_INPUT,) = range(70, 71)

AFFILIATE_PARTNERS: dict[str, dict[str, Any]] = {
    "academy": {
        "name": "PAWNS Academy Partner Exchange/Broker",
        "link_key": "academy_affiliate",
        "fallback_link_key": "bingx",
        "no_deposit_required": True,
        "description": "Compulsory partner registration for PAWNS Academy onboarding (no deposit or trading-volume requirement).",
    },
    "crypto": {
        "name": "PAWNS Crypto Exchange Partner (BingX)",
        "link_key": "bingx",
        "fallback_link_key": "bingx",
        "no_deposit_required": False,
        "description": "Designated PAWNS crypto exchange affiliate link for Crypto Signals onboarding.",
    },
    "forex": {
        "name": "PAWNS Forex Broker Partner",
        "link_key": "broker_1",
        "fallback_link_key": "broker_2",
        "no_deposit_required": False,
        "description": "Designated PAWNS forex broker affiliate link for Forex Signals onboarding.",
    },
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def get_partner_referral_link(context: ContextTypes.DEFAULT_TYPE, partner_key: str) -> str:
    """Resolve the active affiliate referral link for a partner from DB/env settings."""
    bot_mod = _get_bot_helpers()
    partner = AFFILIATE_PARTNERS.get(partner_key, AFFILIATE_PARTNERS["crypto"])
    primary = await bot_mod.get_link(context, partner["link_key"])
    if bot_mod.is_http_url(primary):
        return primary
    fallback = await bot_mod.get_link(context, partner["fallback_link_key"])
    if bot_mod.is_http_url(fallback):
        return fallback
    return ""


async def get_user_affiliate_status(db: Any, telegram_id: int, partner_key: str) -> str:
    """Return 'verified', 'waived', 'pending', 'rejected', or 'unregistered'."""
    user_doc = await db.users.find_one({"telegram_id": telegram_id})
    if not user_doc:
        return "unregistered"
    affiliates = user_doc.get("affiliates") or {}
    entry = affiliates.get(partner_key)
    if isinstance(entry, dict) and entry.get("status"):
        return str(entry["status"])
    # Backwards compatibility: existing verified BingX users count for crypto
    if partner_key == "crypto" and user_doc.get("bingx_verified"):
        return "verified"
    return "unregistered"


def is_affiliate_satisfied(status: str) -> bool:
    """Return True if the member's affiliate status satisfies onboarding."""
    return status in {"verified", "waived"}


async def show_affiliate_hub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display the member's affiliate registration status and partner links."""
    bot_mod = _get_bot_helpers()
    await bot_mod.ensure_user(update, context)
    user = update.effective_user
    db = bot_mod.get_db(context)

    lines = [
        "🔗 <b>PAWNS AFFILIATE REGISTRATION</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "Affiliate registration through our designated PAWNS referral links is compulsory for relevant product onboarding.\n",
        "<i>Note: No deposit or trading-volume requirement is imposed for educational (Academy) access.</i>\n",
        "<b>Your Current Status:</b>",
    ]

    status_badges = {
        "verified": "✅ Verified",
        "waived": "✅ Waived (Admin)",
        "pending": "⏳ Pending Admin Review",
        "rejected": "❌ Rejected — Resubmit",
        "unregistered": "⚪ Not Registered",
    }

    buttons: list[list[InlineKeyboardButton]] = []
    for pkey, pmeta in AFFILIATE_PARTNERS.items():
        st = await get_user_affiliate_status(db, user.id, pkey)
        badge = status_badges.get(st, "⚪ Not Registered")
        lines.append(f"• <b>{html.escape(pmeta['name'])}:</b> {badge}")
        if st not in {"verified", "waived"}:
            buttons.append(
                [InlineKeyboardButton(f"📝 Register / Submit Proof ({pkey.title()})", callback_data=f"aff:start:{pkey}")]
            )

    buttons.append([InlineKeyboardButton("👤 View My Profile", callback_data="profile:view")])
    buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])

    await bot_mod.send_or_edit(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def affiliate_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Prompt user with the designated partner referral link and ask for confirmation proof."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":", 2)
    partner_key = parts[2] if len(parts) > 2 else "crypto"
    if partner_key not in AFFILIATE_PARTNERS:
        partner_key = "crypto"

    partner = AFFILIATE_PARTNERS[partner_key]
    ref_link = await get_partner_referral_link(context, partner_key)

    # Extra broker link option for Forex if broker_2 is configured
    extra_buttons: list[list[InlineKeyboardButton]] = []
    if bot_mod.is_http_url(ref_link):
        extra_buttons.append([InlineKeyboardButton(f"🔗 Open {partner['name']} Link", url=ref_link)])
    if partner_key == "forex":
        broker2_url = await bot_mod.get_link(context, "broker_2")
        if bot_mod.is_http_url(broker2_url):
            b2_name = bot_mod.get_settings(context).broker_2_name
            extra_buttons.append([InlineKeyboardButton(f"🔗 Alternative Broker: {b2_name}", url=broker2_url)])

    extra_buttons.append([InlineKeyboardButton("⬅️ Cancel", callback_data="aff:cancel")])

    no_dep_note = (
        "\n\n✅ <b>Educational Access Policy:</b> No minimum deposit or trading-volume requirement applies to PAWNS Academy access."
        if partner.get("no_deposit_required")
        else ""
    )

    context.user_data["affiliate_flow"] = {
        "partner_key": partner_key,
        "referral_link": ref_link,
    }

    text = (
        f"🔗 <b>AFFILIATE REGISTRATION — {html.escape(partner['name'].upper())}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{html.escape(partner['description'])}{no_dep_note}\n\n"
        "<b>Step 1:</b> Open our designated referral link below and complete your registration.\n"
        "<b>Step 2:</b> Reply right here with your <b>account UID / registered email</b> or upload a <b>registration confirmation screenshot</b>.\n\n"
        "⚠️ <i>Do not send passwords, OTPs, or private keys. Send /cancel to return to the menu.</i>"
    )
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(extra_buttons),
        disable_web_page_preview=True,
    )
    return AFFILIATE_PROOF_INPUT


async def receive_affiliate_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Accept text UID/email or photo/document screenshot proof and send to admins for confirmation."""
    bot_mod = _get_bot_helpers()
    message = update.effective_message
    user = update.effective_user
    flow = context.user_data.get("affiliate_flow")
    if not flow:
        await message.reply_text("Session expired. Please start again from /menu.")
        return ConversationHandler.END

    partner_key = flow["partner_key"]
    partner = AFFILIATE_PARTNERS.get(partner_key, AFFILIATE_PARTNERS["crypto"])

    raw_text = (message.text or message.caption or "").strip()
    if raw_text and bot_mod.FORBIDDEN_SECRET_RE.search(raw_text):
        await message.reply_text(
            "⚠️ For your security, never share passwords, seed phrases, private keys, or OTP codes.\n"
            "Submit only your exchange/broker UID, registered email, or a safe screenshot."
        )
        return AFFILIATE_PROOF_INPUT

    file_id: str | None = None
    file_type: str | None = None
    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    elif message.document:
        file_id = message.document.file_id
        file_type = "document"

    if not raw_text and not file_id:
        await message.reply_text(
            "❌ Please send your account UID / registered email as text, or upload a screenshot of your registration confirmation."
        )
        return AFFILIATE_PROOF_INPUT

    if raw_text and not file_id and len(raw_text) < 3:
        await message.reply_text("❌ Please enter a valid UID or email (at least 3 characters).")
        return AFFILIATE_PROOF_INPUT

    db = bot_mod.get_db(context)
    now = _utc_now()
    ref = bot_mod.make_reference("AFF")
    member_id = await db.ensure_member_id(user.id)

    record = {
        "reference": ref,
        "telegram_id": user.id,
        "member_id": member_id,
        "telegram_username": user.username,
        "full_name": user.full_name,
        "partner_key": partner_key,
        "partner_name": partner["name"],
        "proof_text": bot_mod.clip(raw_text, 200) if raw_text else "",
        "file_id": file_id,
        "file_type": file_type,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
    }
    await db.affiliate_submissions.insert_one(record)

    user_updates: dict[str, Any] = {
        f"affiliates.{partner_key}": {
            "status": "pending",
            "reference": ref,
            "proof_text": record["proof_text"],
            "partner_name": partner["name"],
            "submitted_at": now,
        },
        "updated_at": now,
    }
    if partner_key == "crypto" and record["proof_text"]:
        user_updates["bingx_uid"] = record["proof_text"]

    await db.users.update_one({"telegram_id": user.id}, {"$set": user_updates})
    await db.audit.insert_one(
        {
            "action": "affiliate_submitted",
            "reference": ref,
            "partner_key": partner_key,
            "telegram_id": user.id,
            "created_at": now,
        }
    )

    is_adm = bot_mod.is_admin_user(user.id, context)
    await message.reply_text(
        "⏳ <b>Affiliate Registration Proof Submitted</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Reference:</b> <code>{ref}</code>\n"
        f"<b>Partner:</b> {html.escape(partner['name'])}\n"
        + (f"<b>Submitted ID/Info:</b> <code>{html.escape(record['proof_text'])}</code>\n" if record["proof_text"] else "")
        + ("<b>Screenshot Attached:</b> Yes ✅\n" if file_id else "")
        + "\nYour registration proof has been sent to our administrators for verification. "
        "You will be notified immediately once confirmed, and your profile status will update automatically.",
        parse_mode=ParseMode.HTML,
        reply_markup=bot_mod.main_menu_keyboard(is_admin_user=is_adm),
    )

    # Notify ALL admins (bootstrap + dynamic DB admins)
    admin_text = (
        "🔗 <b>NEW AFFILIATE REGISTRATION PROOF</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Reference:</b> <code>{ref}</code>\n"
        f"<b>Member ID:</b> <code>{html.escape(member_id)}</code>\n"
        f"<b>User:</b> {html.escape(user.full_name)} (@{html.escape(user.username or 'N/A')})\n"
        f"<b>Telegram ID:</b> <code>{user.id}</code>\n"
        f"<b>Partner:</b> {html.escape(partner['name'])} (<code>{partner_key}</code>)\n"
        f"<b>Submitted Proof:</b> <code>{html.escape(record['proof_text'] or 'Screenshot attached')}</code>"
    )
    admin_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve Affiliate", callback_data=f"admin:aff_approve:{ref}", style="success"),
                InlineKeyboardButton("❌ Reject", callback_data=f"admin:aff_reject:{ref}", style="danger"),
            ]
        ]
    )

    admin_messages: list[dict[str, Any]] = []
    for admin_id in bot_mod.get_admin_ids(context):
        try:
            if file_id and file_type == "photo":
                msg = await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=file_id,
                    caption=admin_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_kb,
                )
                admin_messages.append({"chat_id": admin_id, "message_id": msg.message_id, "is_caption": True})
            elif file_id and file_type == "document":
                msg = await context.bot.send_document(
                    chat_id=admin_id,
                    document=file_id,
                    caption=admin_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_kb,
                )
                admin_messages.append({"chat_id": admin_id, "message_id": msg.message_id, "is_caption": True})
            else:
                msg = await context.bot.send_message(
                    chat_id=admin_id,
                    text=admin_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_kb,
                )
                admin_messages.append({"chat_id": admin_id, "message_id": msg.message_id, "is_caption": False})
        except TelegramError as exc:
            LOGGER.warning("Could not send affiliate review to admin %s: %s", admin_id, exc)

    if admin_messages:
        await db.affiliate_submissions.update_one(
            {"reference": ref},
            {"$set": {"admin_messages": admin_messages}},
        )

    context.user_data.pop("affiliate_flow", None)
    return ConversationHandler.END


async def affiliate_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    bot_mod = _get_bot_helpers()
    context.user_data.pop("affiliate_flow", None)
    if update.callback_query:
        await update.callback_query.answer()
    await bot_mod.show_main_menu(update, context)
    return ConversationHandler.END


async def admin_affiliate_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin Approve/Reject handler for affiliate registration submissions."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    admin_user = update.effective_user
    if not bot_mod.is_admin_user(admin_user.id if admin_user else None, context):
        await query.answer("You are not authorised to perform this action.", show_alert=True)
        return

    parts = query.data.split(":", 2)
    action = parts[1]  # aff_approve or aff_reject
    ref = parts[2]
    db = bot_mod.get_db(context)
    now = _utc_now()

    new_status = "verified" if action == "aff_approve" else "rejected"
    sub = await db.affiliate_submissions.find_one_and_update(
        {"reference": ref, "status": "pending"},
        {
            "$set": {
                "status": new_status,
                "reviewed_by": admin_user.id,
                "reviewed_at": now,
                "updated_at": now,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if not sub:
        existing = await db.affiliate_submissions.find_one({"reference": ref})
        curr = existing.get("status", "processed") if existing else "not found"
        await query.answer(f"No change made. Current status: {curr.upper()}", show_alert=True)
        return

    target_uid = sub["telegram_id"]
    partner_key = sub["partner_key"]
    partner_name = sub.get("partner_name", partner_key.title())

    user_set: dict[str, Any] = {
        f"affiliates.{partner_key}.status": new_status,
        f"affiliates.{partner_key}.reviewed_by": admin_user.id,
        f"affiliates.{partner_key}.reviewed_at": now,
        "updated_at": now,
    }
    if partner_key == "crypto" and new_status == "verified":
        user_set["bingx_verified"] = True
        if sub.get("proof_text"):
            user_set["bingx_uid"] = sub["proof_text"]

    await db.users.update_one({"telegram_id": target_uid}, {"$set": user_set})
    await db.audit.insert_one(
        {
            "action": f"affiliate_{new_status}",
            "reference": ref,
            "partner_key": partner_key,
            "telegram_id": target_uid,
            "admin_id": admin_user.id,
            "created_at": now,
        }
    )

    decision_label = "APPROVED ✅" if new_status == "verified" else "REJECTED ❌"
    await query.answer(f"Affiliate registration {decision_label}.")

    base_text = (
        "🔗 <b>AFFILIATE REGISTRATION REVIEW</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Reference:</b> <code>{ref}</code>\n"
        f"<b>Member ID:</b> <code>{html.escape(str(sub.get('member_id') or 'N/A'))}</code>\n"
        f"<b>User:</b> {html.escape(str(sub.get('full_name') or ''))} (@{html.escape(str(sub.get('telegram_username') or 'N/A'))})\n"
        f"<b>Partner:</b> {html.escape(partner_name)}\n"
        f"<b>Proof:</b> <code>{html.escape(str(sub.get('proof_text') or 'Screenshot'))}</code>\n\n"
        f"<b>Decision:</b> {decision_label}\n"
        f"<b>Reviewed by:</b> {html.escape(admin_user.full_name)}"
    )

    admin_msgs = sub.get("admin_messages") or []
    if admin_msgs:
        await bot_mod.broadcast_admin_review_update(context, admin_msgs, base_text, reply_markup=None)
    elif query.message:
        await bot_mod.edit_admin_review_message(query.message, base_text, reply_markup=None)

    # Notify member with direct continuation button
    if new_status == "verified":
        continue_map = {
            "academy": ("🎓 Continue to PAWNS Academy ($30)", "service:academy"),
            "crypto": ("📈 Subscribe to Signals", "service:signals"),
            "forex": ("📈 Subscribe to Signals", "service:signals"),
        }
        btn_label, btn_cb = continue_map.get(partner_key, ("⬅️ Main Menu", "menu"))
        user_msg = (
            "✅ <b>Affiliate Registration Verified!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Your affiliate registration for <b>{html.escape(partner_name)}</b> (Ref: <code>{ref}</code>) has been verified.\n\n"
            "Your member profile has been updated. You can now proceed with your onboarding below:"
        )
        user_kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(btn_label, callback_data=btn_cb)],
                [InlineKeyboardButton("👤 View My Profile", callback_data="profile:view")],
            ]
        )
    else:
        support_url = await bot_mod.get_link(context, "support")
        rows = [[InlineKeyboardButton("🔄 Resubmit Affiliate Proof", callback_data=f"aff:start:{partner_key}")]]
        if bot_mod.is_http_url(support_url):
            rows.append([InlineKeyboardButton("🛟 Contact Support", url=support_url)])
        rows.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")])
        user_msg = (
            "❌ <b>Affiliate Registration Could Not Be Verified</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Your registration proof for <b>{html.escape(partner_name)}</b> (Ref: <code>{ref}</code>) was not approved.\n\n"
            "Please verify you signed up using our official PAWNS referral link and resubmit, or contact support."
        )
        user_kb = InlineKeyboardMarkup(rows)

    try:
        await context.bot.send_message(
            chat_id=target_uid,
            text=user_msg,
            parse_mode=ParseMode.HTML,
            reply_markup=user_kb,
        )
    except TelegramError as exc:
        LOGGER.warning("Could not notify user %s of affiliate decision: %s", target_uid, exc)

