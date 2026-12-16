"""Dynamic /profile member dashboard scoped to each user's active roles and memberships."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from pawns_bot.affiliate import AFFILIATE_PARTNERS, get_user_affiliate_status
from pawns_bot.signals import find_upgradeable_subscription, get_active_signal_subscriptions


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def show_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display the member's profile details tailored to their memberships, IDs, and affiliate status."""
    bot_mod = _get_bot_helpers()
    user_doc = await bot_mod.ensure_user(update, context)
    user = update.effective_user
    if not user or not user_doc:
        return

    db = bot_mod.get_db(context)
    member_id = await db.ensure_member_id(user.id)
    # Re-fetch updated doc
    user_doc = await db.users.find_one({"telegram_id": user.id}) or user_doc

    reg_at = user_doc.get("registered_at")
    reg_str = reg_at.strftime("%Y-%m-%d") if isinstance(reg_at, datetime) else "N/A"
    role_str = "Administrator 🛠" if bot_mod.is_admin_user(user.id, context) else "Member"

    lines = [
        "👤 <b>MY PAWNS PROFILE</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Member ID:</b> <code>{html.escape(member_id)}</code>",
        f"• <b>Name:</b> {html.escape(user.full_name)}",
        f"• <b>Username:</b> @{html.escape(user.username)}" if user.username else "• <b>Username:</b> Not set",
        f"• <b>Telegram ID:</b> <code>{user.id}</code>",
        f"• <b>Role:</b> {role_str}",
        f"• <b>Member Since:</b> {reg_str}",
    ]

    # Academy section (shown if student has enrolled or holds a Student ID)
    enrollment = await db.academy_enrollments.find_one({"telegram_id": user.id})
    student_id = user_doc.get("student_id") or (enrollment.get("student_id") if enrollment else None)
    acad_info = user_doc.get("academy") or {}
    if student_id or enrollment or acad_info:
        acad_status = (enrollment or {}).get("status") or acad_info.get("status") or "active"
        lines.extend(
            [
                "",
                "🎓 <b>PAWNS ACADEMY</b>",
                f"• <b>Student ID:</b> <code>{html.escape(str(student_id or 'Pending'))}</code>",
                f"• <b>Status:</b> <code>{html.escape(str(acad_status).upper())}</code>",
            ]
        )

    # Signals section (shown if user has active or recent subscriptions)
    active_subs = await get_active_signal_subscriptions(db, user.id)
    now = _utc_now()
    if active_subs:
        lines.append("")
        lines.append("📈 <b>ACTIVE SIGNALS SUBSCRIPTIONS</b>")
        for sub in active_subs:
            exp = sub.get("expires_at")
            if isinstance(exp, datetime):
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                days_left = max(0, (exp - now).days)
                exp_str = f"{exp.strftime('%Y-%m-%d')} ({days_left}d left)"
            else:
                exp_str = "Active"
            lines.append(
                f"• <b>{html.escape(str(sub.get('service_name') or sub.get('service')))}:</b> Expires <code>{exp_str}</code>"
            )
    else:
        # Check if user has an expired subscription
        expired_sub = await db.subscriptions.find_one({"telegram_id": user.id, "status": "expired"})
        if expired_sub:
            lines.extend(
                [
                    "",
                    "📈 <b>SIGNALS SUBSCRIPTION</b>",
                    f"• <b>Last Plan:</b> {html.escape(str(expired_sub.get('service_name') or expired_sub.get('service')))} — <code>EXPIRED 🔴</code>",
                ]
            )

    # Investor section (shown if user has an Investor ID or investor status)
    inv_doc = await db.investments.find_one({"telegram_id": user.id})
    investor_id = user_doc.get("investor_id") or (inv_doc.get("investor_id") if inv_doc else None)
    inv_status = (inv_doc or {}).get("status") or user_doc.get("investor_status")
    if investor_id or inv_status:
        lines.append("")
        lines.append("💼 <b>PAWNS INVESTMENT</b>")
        if investor_id:
            lines.append(f"• <b>Investor ID:</b> <code>{html.escape(str(investor_id))}</code>")
        lines.append(f"• <b>Status:</b> <code>{html.escape(str(inv_status or 'registered').upper())}</code>")
        if inv_doc:
            comm = inv_doc.get("commencement_date")
            mat = inv_doc.get("maturity_date")
            if isinstance(comm, datetime):
                lines.append(f"• <b>Commencement:</b> {comm.strftime('%Y-%m-%d')}")
            if isinstance(mat, datetime):
                lines.append(f"• <b>Maturity Date:</b> {mat.strftime('%Y-%m-%d')}")

    # Affiliate section (always shown if any affiliate submitted, or compact summary)
    aff_badges = {
        "verified": "✅ Verified",
        "waived": "✅ Waived",
        "pending": "⏳ Pending Review",
        "rejected": "❌ Rejected",
        "unregistered": "⚪ Not Registered",
    }
    aff_lines: list[str] = []
    for pkey, pmeta in AFFILIATE_PARTNERS.items():
        st = await get_user_affiliate_status(db, user.id, pkey)
        if st != "unregistered":
            aff_lines.append(f"• <b>{html.escape(pkey.title())}:</b> {aff_badges.get(st, st)}")

    lines.append("")
    lines.append("🔗 <b>AFFILIATE STATUS</b>")
    if aff_lines:
        lines.extend(aff_lines)
    else:
        lines.append("• <i>No affiliate registrations submitted yet.</i>")

    buttons: list[list[InlineKeyboardButton]] = []
    upgradeable = find_upgradeable_subscription(active_subs)
    if upgradeable:
        buttons.append(
            [InlineKeyboardButton("⬆️ Upgrade to Complete Signals Package", callback_data="signals:upgrade_complete", style="success")]
        )
    buttons.append([InlineKeyboardButton("🔗 Manage Affiliate Registrations", callback_data="aff:hub")])
    buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])

    await bot_mod.send_or_edit(update, "\n".join(lines), InlineKeyboardMarkup(buttons))

