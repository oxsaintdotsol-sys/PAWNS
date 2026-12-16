"""PAWNS Signals ($10 Crypto / $15 Forex / $20 Complete) & Individual->Complete Upgrade flows."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, ConversationHandler

from pawns_bot.access_manager import rooms_for_service
from pawns_bot.affiliate import get_user_affiliate_status, is_affiliate_satisfied

LOGGER = logging.getLogger("PAWNS.Signals")

SIGNALS_PLANS: dict[str, dict[str, Any]] = {
    "signals_crypto": {
        "name": "PAWNS Crypto Signals",
        "price_usd": Decimal("10"),
        "setting_key": "fee_signals_crypto",
        "rooms": ["crypto"],
        "required_affiliates": ["crypto"],
        "summary": "Access to the PAWNS Crypto Signals room ($10/month).",
    },
    "signals_forex": {
        "name": "PAWNS Forex Signals",
        "price_usd": Decimal("15"),
        "setting_key": "fee_signals_forex",
        "rooms": ["forex"],
        "required_affiliates": ["forex"],
        "summary": "Access to the PAWNS Forex Signals room ($15/month).",
    },
    "signals_complete": {
        "name": "PAWNS Complete Signals Package (Crypto + Forex)",
        "price_usd": Decimal("20"),
        "setting_key": "fee_signals_complete",
        "rooms": ["crypto", "forex"],
        "required_affiliates": ["crypto", "forex"],
        "summary": "Access to both PAWNS Crypto & Forex Signal rooms ($20/month).",
    },
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def get_signal_price(context: ContextTypes.DEFAULT_TYPE, plan_key: str) -> Decimal:
    bot_mod = _get_bot_helpers()
    db = bot_mod.get_db(context)
    plan = SIGNALS_PLANS[plan_key]
    raw = await db.get_setting(plan["setting_key"], str(plan["price_usd"]))
    try:
        return Decimal(str(raw))
    except Exception:
        return plan["price_usd"]


async def get_active_signal_subscriptions(db: Any, telegram_id: int) -> list[dict[str, Any]]:
    """Return active non-expired signal subscriptions for a member."""
    now = _utc_now()
    active: list[dict[str, Any]] = []
    cursor = db.subscriptions.find({"telegram_id": telegram_id, "status": "active"})
    async for sub in cursor:
        exp = sub.get("expires_at")
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= now:
                continue
        active.append(sub)
    return active


def find_upgradeable_subscription(active_subs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return an active individual Crypto or Forex subscription if user does not already hold Complete."""
    for sub in active_subs:
        if sub.get("service") == "signals_complete":
            return None
    for sub in active_subs:
        if sub.get("service") in {"signals_crypto", "crypto", "signals_forex", "forex_live", "forex_prop"}:
            return sub
    return None


async def compute_upgrade_difference(context: ContextTypes.DEFAULT_TYPE, from_service: str) -> Decimal:
    """Charge the exact difference between the Complete Package ($20) and current individual plan."""
    complete_price = await get_signal_price(context, "signals_complete")
    if from_service in {"signals_crypto", "crypto"}:
        base_price = await get_signal_price(context, "signals_crypto")
    else:
        base_price = await get_signal_price(context, "signals_forex")
    diff = complete_price - base_price
    return max(Decimal("1"), diff)


async def show_signals_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display the new streamlined PAWNS Signals catalog ($10 / $15 / $20) + Upgrade CTA if eligible."""
    bot_mod = _get_bot_helpers()
    await bot_mod.ensure_user(update, context)
    user = update.effective_user
    db = bot_mod.get_db(context)

    p_crypto = await get_signal_price(context, "signals_crypto")
    p_forex = await get_signal_price(context, "signals_forex")
    p_complete = await get_signal_price(context, "signals_complete")

    active_subs = await get_active_signal_subscriptions(db, user.id)
    upgradeable = find_upgradeable_subscription(active_subs)

    status_lines: list[str] = []
    if active_subs:
        status_lines.append("<b>Your Active Signal Access:</b>")
        for sub in active_subs:
            exp = sub.get("expires_at")
            exp_str = exp.strftime("%Y-%m-%d") if isinstance(exp, datetime) else "Active"
            status_lines.append(f"• {html.escape(str(sub.get('service_name') or sub.get('service')))} — expires <code>{exp_str}</code>")
        status_lines.append("")

    text = (
        "📈 <b>PAWNS SIGNALS — MONTHLY SUBSCRIPTIONS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        + ("\n".join(status_lines) + "\n" if status_lines else "")
        + "Choose your monthly trading signals room:\n\n"
        f"🪙 <b>Crypto Signals — ${p_crypto}/month</b>\n"
        "Access to the PAWNS Crypto Signals room.\n\n"
        f"💱 <b>Forex Signals — ${p_forex}/month</b>\n"
        "Access to the PAWNS Forex Signals room.\n\n"
        f"💎 <b>Complete Signals Package — ${p_complete}/month</b>\n"
        "Crypto + Forex combined — access to <b>both</b> signal rooms (save $5/month).\n\n"
        "<i>Note: Affiliate link registration for the relevant exchange/broker is compulsory for onboarding. "
        "Access is activated automatically once your payment is confirmed.</i>"
    )

    buttons: list[list[InlineKeyboardButton]] = []
    if upgradeable:
        diff = await compute_upgrade_difference(context, upgradeable.get("service", "signals_crypto"))
        buttons.append(
            [
                InlineKeyboardButton(
                    f"⬆️ Upgrade to Complete Package (Pay ${diff} Difference)",
                    callback_data="signals:upgrade_complete",
                    style="success",
                )
            ]
        )

    buttons.extend(
        [
            [InlineKeyboardButton(f"🪙 Crypto Signals — ${p_crypto}/mo", callback_data="signals:select:signals_crypto")],
            [InlineKeyboardButton(f"💱 Forex Signals — ${p_forex}/mo", callback_data="signals:select:signals_forex")],
            [InlineKeyboardButton(f"💎 Complete Signals (Crypto + Forex) — ${p_complete}/mo", callback_data="signals:select:signals_complete")],
            [InlineKeyboardButton("🔗 Affiliate Registration Status", callback_data="aff:hub")],
            [InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")],
        ]
    )

    await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def _missing_affiliates_for_plan(db: Any, telegram_id: int, plan_key: str) -> list[str]:
    required = SIGNALS_PLANS[plan_key]["required_affiliates"]
    missing: list[str] = []
    for partner_key in required:
        st = await get_user_affiliate_status(db, telegram_id, partner_key)
        if not is_affiliate_satisfied(st):
            missing.append(partner_key)
    return missing


async def signals_select_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point into payment flow for signals_crypto, signals_forex, or signals_complete."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    db = bot_mod.get_db(context)

    plan_key = query.data.split(":", 2)[2]
    if plan_key not in SIGNALS_PLANS:
        return ConversationHandler.END

    plan = SIGNALS_PLANS[plan_key]
    missing = await _missing_affiliates_for_plan(db, user.id, plan_key)
    if missing:
        buttons = [
            [InlineKeyboardButton(f"🔗 Complete {pk.title()} Affiliate Registration", callback_data=f"aff:start:{pk}")]
            for pk in missing
        ]
        buttons.append([InlineKeyboardButton("⬅️ Back to Signals", callback_data="service:signals")])
        missing_str = ", ".join(pk.title() for pk in missing)
        await query.edit_message_text(
            "🔗 <b>Affiliate Registration Required</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"To subscribe to <b>{html.escape(plan['name'])}</b>, please complete and verify your compulsory PAWNS affiliate registration for: <b>{html.escape(missing_str)}</b>.\n\n"
            "Tap below to open the referral link and submit your confirmation proof:",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return ConversationHandler.END

    payment_info = await bot_mod.get_service_payment_info(context, plan_key, duration="1m")
    context.user_data["registration"] = {
        "service": plan_key,
        "full_name": user.full_name if user else "",
        "duration_key": "1m",
        "duration": "1 month",
        "track": "signals",
        "payment_info": payment_info,
    }

    if plan_key in ("signals_forex", "signals_complete"):
        return await bot_mod.prompt_payment_method(update, context)

    context.user_data["registration"]["payment_method"] = "crypto"
    text, keyboard = bot_mod.render_crypto_payment_screen(payment_info, track="standard")
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    return bot_mod.PAYMENT_DETAILS


async def signals_upgrade_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Upgrade an active Crypto ($10) or Forex ($15) subscription to Complete ($20) by paying the difference."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    db = bot_mod.get_db(context)

    active_subs = await get_active_signal_subscriptions(db, user.id)
    current_sub = find_upgradeable_subscription(active_subs)
    if not current_sub:
        await query.edit_message_text(
            "ℹ️ You do not have an active individual Crypto or Forex subscription eligible for upgrade (or you already hold the Complete Signals Package).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Signals", callback_data="service:signals")]]),
        )
        return ConversationHandler.END

    # Ensure the affiliate for the newly added room is also verified
    missing = await _missing_affiliates_for_plan(db, user.id, "signals_complete")
    if missing:
        buttons = [
            [InlineKeyboardButton(f"🔗 Complete {pk.title()} Affiliate Registration", callback_data=f"aff:start:{pk}")]
            for pk in missing
        ]
        buttons.append([InlineKeyboardButton("⬅️ Back to Signals", callback_data="service:signals")])
        missing_str = ", ".join(pk.title() for pk in missing)
        await query.edit_message_text(
            "🔗 <b>Affiliate Registration Needed for Upgrade</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Before upgrading to the Complete Signals Package, please complete your affiliate registration for: <b>{html.escape(missing_str)}</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return ConversationHandler.END

    from_service = current_sub.get("service", "signals_crypto")
    diff_amount = await compute_upgrade_difference(context, from_service)
    exp = current_sub.get("expires_at")
    exp_str = exp.strftime("%Y-%m-%d %H:%M UTC") if isinstance(exp, datetime) else "current cycle end"

    payment_info = await bot_mod.get_service_payment_info(
        context,
        "signals_complete",
        duration="1m",
        override_amount=str(diff_amount),
    )
    payment_info["service_name"] = "Upgrade to Complete Signals Package (Crypto + Forex)"

    context.user_data["registration"] = {
        "service": "signals_complete",
        "full_name": user.full_name if user else "",
        "duration_key": "1m",
        "duration": f"Upgrade (keeps expiry: {exp_str})",
        "track": "upgrade",
        "is_upgrade": True,
        "upgrade_from_reference": current_sub.get("reference"),
        "upgrade_from_service": from_service,
        "preserve_expires_at": exp,
        "payment_info": payment_info,
    }

    return await bot_mod.prompt_payment_method(update, context)


async def activate_signal_subscription(
    db: Any,
    submission: dict[str, Any],
    room_links: dict[str, str] | None = None,
    fallback_invite_link: str | None = None,
    duration_days: int = 30,
) -> dict[str, Any]:
    """Activate (or renew/upgrade) a Signal subscription with stacking or expiry preservation."""
    now = _utc_now()
    telegram_id = submission["telegram_id"]
    service = submission["service"]
    service_name = submission.get("service_name", SIGNALS_PLANS.get(service, {}).get("name", service))
    reference = submission["reference"]
    rooms = rooms_for_service(service)

    is_upgrade = bool(submission.get("is_upgrade"))
    preserve_expires_at = submission.get("preserve_expires_at")

    if is_upgrade and isinstance(preserve_expires_at, datetime):
        if preserve_expires_at.tzinfo is None:
            preserve_expires_at = preserve_expires_at.replace(tzinfo=timezone.utc)
        expires_at = preserve_expires_at if preserve_expires_at > now else now + timedelta(days=duration_days)
        # Mark old individual subscription as upgraded so it won't trigger expiry kicks
        old_ref = submission.get("upgrade_from_reference")
        if old_ref:
            await db.subscriptions.update_one(
                {"reference": old_ref, "telegram_id": telegram_id},
                {
                    "$set": {
                        "status": "upgraded",
                        "upgraded_to_ref": reference,
                        "updated_at": now,
                    }
                },
            )
    else:
        # Renewal stacking: if user already has an active sub for the same service, extend from its expiry
        existing = await db.subscriptions.find_one(
            {"telegram_id": telegram_id, "service": service, "status": "active"}
        )
        base_start = now
        if existing and isinstance(existing.get("expires_at"), datetime):
            prev_exp = existing["expires_at"]
            if prev_exp.tzinfo is None:
                prev_exp = prev_exp.replace(tzinfo=timezone.utc)
            if prev_exp > now:
                base_start = prev_exp
            await db.subscriptions.update_one(
                {"reference": existing["reference"]},
                {"$set": {"status": "renewed", "renewed_to_ref": reference, "updated_at": now}},
            )
        expires_at = base_start + timedelta(days=duration_days)

    sub_doc: dict[str, Any] = {
        "telegram_id": telegram_id,
        "telegram_username": submission.get("telegram_username"),
        "reference": reference,
        "service": service,
        "service_name": service_name,
        "track": submission.get("track", "signals"),
        "rooms": rooms,
        "duration_key": submission.get("duration_key", "1m"),
        "duration_days": duration_days,
        "start_date": now,
        "expires_at": expires_at,
        "status": "active",
        "is_upgrade": is_upgrade,
        "upgraded_from_ref": submission.get("upgrade_from_reference"),
        "expiry_warning_sent": False,
        "reminders_sent": {"7d": False, "3d": False, "1d": False},
        "room_links": room_links or {},
        "invite_link": fallback_invite_link or next(iter((room_links or {}).values()), None),
        "created_at": now,
        "updated_at": now,
    }
    await db.subscriptions.insert_one(sub_doc)
    await db.users.update_one(
        {"telegram_id": telegram_id},
        {
            "$set": {
                f"subscriptions.{service}": {
                    "status": "active",
                    "expires_at": expires_at,
                    "reference": reference,
                    "rooms": rooms,
                    "duration_key": sub_doc["duration_key"],
                    "invite_link": sub_doc["invite_link"],
                },
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return sub_doc

