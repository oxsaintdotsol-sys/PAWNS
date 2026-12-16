"""PAWNS Investment module: regulatory kill-switch (/toggleinvestment), legal consent logging,
KYC storage, Investor ID lifecycle, and scoped admin /investorreport dispatch flow.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes, ConversationHandler

from pawns_bot.security import encrypt_json, hash_document_text, mask_sensitive

LOGGER = logging.getLogger("PAWNS.Investment")

# Non-overlapping conversation states: 80-95
(
    INV_AGREEMENT,
    INV_APP_FULL_NAME,
    INV_APP_AMOUNT,
    INV_KYC_DETAILS,
) = range(80, 84)

(
    INV_REPORT_ID_INPUT,
    INV_REPORT_TYPE_SELECT,
    INV_REPORT_BODY_INPUT,
    INV_REPORT_CONFIRM,
) = range(85, 89)

INVESTMENT_MIN_USD = Decimal("100")
INVESTMENT_DURATION_MONTHS = 3
INVESTMENT_DURATION_DAYS = 90
INVESTMENT_PERFORMANCE_OBJECTIVE = "200%"
INVESTMENT_MAX_DRAWDOWN = "45%"
INVESTMENT_AGREEMENT_VERSION = "PAWNS-INV-AGR-2026-V1"

INVESTMENT_AGREEMENT_TEXT = (
    "📄 <b>PAWNS INVESTMENT AGREEMENT &amp; RISK DISCLOSURE</b>\n"
    f"<i>Version: {INVESTMENT_AGREEMENT_VERSION}</i>\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    "<b>Proposed Investment Terms:</b>\n"
    f"• <b>Minimum Investment:</b> ${INVESTMENT_MIN_USD} USD\n"
    f"• <b>Investment Duration:</b> {INVESTMENT_DURATION_MONTHS} months ({INVESTMENT_DURATION_DAYS} days)\n"
    f"• <b>Performance Objective:</b> {INVESTMENT_PERFORMANCE_OBJECTIVE} return\n"
    f"• <b>Maximum Drawdown Threshold:</b> {INVESTMENT_MAX_DRAWDOWN}\n\n"
    "⚠️ <b>MANDATORY RISK DISCLOSURE:</b>\n"
    "1. <b>No Guaranteed Returns:</b> The 200% figure is strictly a <b>performance objective</b>, NOT a guaranteed return. Actual performance may be lower or negative.\n"
    "2. <b>Risk of Capital Loss:</b> Trading financial and digital asset markets carries a high level of risk. <b>Loss of invested capital is possible</b>, up to and potentially beyond targeted drawdown thresholds during extreme market events.\n"
    "3. <b>KYC &amp; Regulatory Compliance:</b> Participation is subject to identity verification (KYC), approved custody/payment structure, and applicable legal terms.\n"
    "4. <b>Legal Consent Record:</b> By tapping <b>Accept</b> below, you confirm that you have read, understood, and legally accepted this Investment Agreement and Risk Disclosure. Your acceptance timestamp, Telegram ID, and document hash will be permanently recorded."
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


async def is_investment_enabled(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check runtime DB toggle first, falling back to Settings (disabled by default)."""
    bot_mod = _get_bot_helpers()
    db = bot_mod.get_db(context)
    settings = bot_mod.get_settings(context)
    default_str = "true" if settings.private_investment_enabled else "false"
    raw = await db.get_setting("investment_enabled", default_str)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


# --- Admin Toggle Slash Command (/toggleinvestment) ---
async def admin_toggle_investment_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only slash command to view and toggle PAWNS Investment onboarding ON/OFF."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    enabled = await is_investment_enabled(context)
    status_badge = "🟢 ENABLED (Accepting Applications)" if enabled else "🔒 DISABLED (Regulatory Gate Active)"

    if context.args:
        arg = context.args[0].strip().lower()
        if arg in {"off", "disable", "false", "0"}:
            db = bot_mod.get_db(context)
            await db.set_setting("investment_enabled", "false", admin_id=update.effective_user.id)
            await update.effective_message.reply_text(
                "🔒 <b>PAWNS Investment Onboarding DISABLED</b>\n\n"
                "Investment applications and fund acceptance are now locked.",
                parse_mode=ParseMode.HTML,
            )
            return

    text = (
        "🔐 <b>PAWNS INVESTMENT — ACCESS TOGGLE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Current Status:</b> {status_badge}\n\n"
        "⚠️ <i>Important: Investment onboarding and fund acceptance must remain DISABLED until "
        "appropriate regulatory authorization and custody arrangements are formally in place.</i>"
    )
    if enabled:
        buttons = [
            [InlineKeyboardButton("🔒 Disable Investment Onboarding", callback_data="admin:inv_toggle:off", style="danger")],
            [InlineKeyboardButton("⬅️ Admin Control Center", callback_data="admin:menu")],
        ]
    else:
        buttons = [
            [InlineKeyboardButton("⚠️ Confirm Regulatory Clearance & Enable", callback_data="admin:inv_toggle:confirm_on")],
            [InlineKeyboardButton("⬅️ Admin Control Center", callback_data="admin:menu")],
        ]

    await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def admin_toggle_investment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle inline confirmation callbacks for /toggleinvestment."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    admin_user = update.effective_user
    if not bot_mod.is_admin_user(admin_user.id if admin_user else None, context):
        await query.answer("You are not authorised.", show_alert=True)
        return

    await query.answer()
    action = query.data.split(":", 2)[2]
    db = bot_mod.get_db(context)

    if action == "confirm_on":
        await query.edit_message_text(
            "⚠️ <b>FINAL REGULATORY CONFIRMATION</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "Are you sure you want to <b>ENABLE</b> PAWNS Investment onboarding and fund acceptance?\n\n"
            "Confirm only if regulatory authorization and approved custody arrangements are officially in place.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("✅ Yes, Enable Investment Onboarding", callback_data="admin:inv_toggle:on", style="success")],
                    [InlineKeyboardButton("❌ Keep Disabled", callback_data="admin:inv_toggle:cancel", style="danger")],
                ]
            ),
        )
        return

    if action == "on":
        await db.set_setting("investment_enabled", "true", admin_id=admin_user.id)
        await query.edit_message_text(
            "🟢 <b>PAWNS Investment Onboarding ENABLED</b>\n\n"
            f"Enabled by <b>{html.escape(admin_user.full_name)}</b> (logged in audit trail).\n"
            "You can disable it anytime via <code>/toggleinvestment off</code>.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Admin Control Center", callback_data="admin:menu")]]),
        )
        return

    if action == "off":
        await db.set_setting("investment_enabled", "false", admin_id=admin_user.id)
        await query.edit_message_text(
            "🔒 <b>PAWNS Investment Onboarding DISABLED</b>\n\n"
            f"Disabled by <b>{html.escape(admin_user.full_name)}</b> (logged in audit trail).",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Admin Control Center", callback_data="admin:menu")]]),
        )
        return

    # cancel
    await admin_toggle_investment_cmd(update, context)


# --- User-Facing Investment Hub & Onboarding ---
async def show_investment_hub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display active investor dashboard OR proposed investment terms (respecting regulatory toggle)."""
    bot_mod = _get_bot_helpers()
    await bot_mod.ensure_user(update, context)
    user = update.effective_user
    db = bot_mod.get_db(context)

    inv_doc = await db.investments.find_one({"telegram_id": user.id}) if user else None
    user_doc = await db.users.find_one({"telegram_id": user.id}) if user else None
    is_active = bool(
        (inv_doc and inv_doc.get("status") == "active")
        or (user_doc and user_doc.get("investor_status") == "active")
    )

    if is_active:
        inv_id = (inv_doc or {}).get("investor_id") or (user_doc or {}).get("investor_id") or "Assigned"
        details = (user_doc or {}).get("investor_details", {})
        principal = (inv_doc or {}).get("amount") or details.get("amount") or details.get("investment_amount") or "N/A"
        comm = (inv_doc or {}).get("commencement_date") or details.get("start_date") or details.get("onboarded_at")
        mat = (inv_doc or {}).get("maturity_date")
        comm_str = comm.strftime("%Y-%m-%d") if isinstance(comm, datetime) else str(comm or "Active")[:10]
        mat_str = mat.strftime("%Y-%m-%d") if isinstance(mat, datetime) else "3 months from commencement"
        reports_cnt = (inv_doc or {}).get("reports_sent_count", 0)

        text = (
            "💼 <b>PAWNS INVESTOR HUB</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Welcome back, <b>{html.escape(user.full_name)}</b>!\n\n"
            f"• <b>Investor ID:</b> <code>{html.escape(str(inv_id))}</code>\n"
            f"• <b>Principal:</b> ${html.escape(str(principal))} USD\n"
            f"• <b>Duration:</b> {INVESTMENT_DURATION_MONTHS} months\n"
            f"• <b>Performance Objective:</b> {INVESTMENT_PERFORMANCE_OBJECTIVE} <i>(not guaranteed)</i>\n"
            f"• <b>Max Drawdown Threshold:</b> {INVESTMENT_MAX_DRAWDOWN}\n"
            f"• <b>Commencement Date:</b> {html.escape(comm_str)}\n"
            f"• <b>Maturity Date:</b> {html.escape(mat_str)}\n"
            f"• <b>Reports Received:</b> {reports_cnt}\n"
            "• <b>Status:</b> <code>ACTIVE ✅</code>\n\n"
            "<i>Performance reports and final maturity statements are delivered directly in this chat by PAWNS portfolio administrators.</i>"
        )
        support_url = await bot_mod.get_link(context, "support")
        buttons = [
            [InlineKeyboardButton("📊 Request Status Update", callback_data="inv:report")],
            [InlineKeyboardButton("💸 Request Withdrawal", callback_data="inv:withdraw")],
            [InlineKeyboardButton("📄 Termination of Contract", callback_data="inv:terminate")],
        ]
        if bot_mod.is_http_url(support_url):
            buttons.append([InlineKeyboardButton("💬 Contact Support", url=support_url)])
        buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])
        await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))
        return

    enabled = await is_investment_enabled(context)
    min_inv = await db.get_setting("minimum_investment", str(INVESTMENT_MIN_USD))

    text = (
        "💼 <b>PAWNS INVESTMENT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Proposed Investment Terms:</b>\n"
        f"• <b>Minimum Investment:</b> ${html.escape(str(min_inv))}\n"
        f"• <b>Investment Duration:</b> {INVESTMENT_DURATION_MONTHS} months\n"
        f"• <b>Performance Objective:</b> {INVESTMENT_PERFORMANCE_OBJECTIVE} return\n"
        f"• <b>Maximum Drawdown Threshold:</b> {INVESTMENT_MAX_DRAWDOWN}\n\n"
        "⚠️ <b>Important Risk Notice:</b> The 200% figure is a <b>performance objective, not a guaranteed return</b>. "
        "All investors must understand that <b>loss of capital is possible</b>."
    )

    buttons: list[list[InlineKeyboardButton]] = []
    if enabled:
        buttons.append([InlineKeyboardButton("📝 Start Investment Application", callback_data="inv_apply:start", style="success")])
    else:
        text += (
            "\n\n🔒 <b>Status: Currently Disabled</b>\n"
            "<i>Investment onboarding and fund acceptance remain disabled until the appropriate "
            "regulatory authorization and custody arrangements are in place.</i>"
        )
        buttons.append([InlineKeyboardButton("🔒 Onboarding Currently Disabled", callback_data="not_configured:private_investment")])

    buttons.append([InlineKeyboardButton("📄 Investment Terms & Risk Policy", callback_data="terms:investment")])
    buttons.append([InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")])

    await bot_mod.send_or_edit(update, text, InlineKeyboardMarkup(buttons))


async def inv_apply_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Step 1: Verify investment gate is ON, then show full Agreement & Risk Disclosure with green Accept button."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()

    if not await is_investment_enabled(context):
        await query.edit_message_text(
            "🔒 <b>PAWNS Investment Onboarding Disabled</b>\n\n"
            "Investment onboarding and fund acceptance remain disabled until regulatory authorization "
            "and custody arrangements are in place.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="menu")]]),
        )
        return ConversationHandler.END

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ I Accept Terms & Risk Disclosure",
                    callback_data="inv_consent:accept",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    "❌ Decline & Return to Menu",
                    callback_data="inv_consent:decline",
                    style="danger",
                )
            ],
        ]
    )
    await query.edit_message_text(
        INVESTMENT_AGREEMENT_TEXT,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return INV_AGREEMENT


async def inv_receive_consent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Record immutable legal consent in db.legal_consents and proceed to application details."""
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()

    if not await is_investment_enabled(context):
        await query.edit_message_text(
            "🔒 Investment onboarding is currently disabled.",
            reply_markup=bot_mod.back_keyboard("menu"),
        )
        return ConversationHandler.END

    if query.data != "inv_consent:accept":
        await query.edit_message_text(
            "You declined the Investment Agreement & Risk Disclosure. No application was submitted.",
            reply_markup=bot_mod.main_menu_keyboard(is_admin_user=bot_mod.is_admin_user(update.effective_user.id, context)),
        )
        return ConversationHandler.END

    user = update.effective_user
    db = bot_mod.get_db(context)
    now = _utc_now()
    member_id = await db.ensure_member_id(user.id)
    consent_ref = bot_mod.make_reference("LEG")
    doc_hash = hash_document_text(INVESTMENT_AGREEMENT_TEXT)

    consent_record = {
        "reference": consent_ref,
        "telegram_id": user.id,
        "member_id": member_id,
        "telegram_username": user.username,
        "full_name": user.full_name,
        "document_type": "investment_agreement_and_risk_disclosure",
        "document_version": INVESTMENT_AGREEMENT_VERSION,
        "document_text_hash": doc_hash,
        "accepted": True,
        "accepted_at": now,
        "chat_id": query.message.chat_id if query.message else user.id,
        "message_id": query.message.message_id if query.message else None,
        "callback_query_id": query.id,
    }
    await db.legal_consents.insert_one(consent_record)
    await db.users.update_one(
        {"telegram_id": user.id},
        {
            "$set": {
                "last_legal_consent": {
                    "reference": consent_ref,
                    "document_version": INVESTMENT_AGREEMENT_VERSION,
                    "document_text_hash": doc_hash,
                    "accepted_at": now,
                },
                "updated_at": now,
            }
        },
        upsert=True,
    )
    await db.audit.insert_one(
        {
            "action": "investment_legal_consent_accepted",
            "reference": consent_ref,
            "telegram_id": user.id,
            "document_version": INVESTMENT_AGREEMENT_VERSION,
            "created_at": now,
        }
    )

    context.user_data["inv_application"] = {
        "consent_reference": consent_ref,
        "consent_accepted_at": now,
        "document_version": INVESTMENT_AGREEMENT_VERSION,
        "duration_key": "3m",
        "duration": "3 months",
        "performance_objective": INVESTMENT_PERFORMANCE_OBJECTIVE,
        "max_drawdown": INVESTMENT_MAX_DRAWDOWN,
    }

    await query.edit_message_text(
        "✅ <b>Agreement &amp; Risk Disclosure Recorded</b>\n"
        f"<i>Consent Ref: <code>{consent_ref}</code></i>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Step 1 of 3 — Investor Registration:</b>\n"
        "Please enter your <b>Full Legal Name</b> as it appears on your government-issued ID:\n\n"
        "<i>Send /cancel to exit at any time.</i>",
        parse_mode=ParseMode.HTML,
    )
    return INV_APP_FULL_NAME


async def inv_receive_full_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    bot_mod = _get_bot_helpers()
    message = update.effective_message
    name = bot_mod.clip(message.text or "", 120)
    if len(name) < 3 or bot_mod.FORBIDDEN_SECRET_RE.search(name):
        await message.reply_text("❌ Please enter your full legal name (at least 3 characters).")
        return INV_APP_FULL_NAME

    app_data = context.user_data.setdefault("inv_application", {})
    app_data["full_name"] = name

    db = bot_mod.get_db(context)
    min_inv = await db.get_setting("minimum_investment", str(INVESTMENT_MIN_USD))
    await message.reply_text(
        "<b>Step 2 of 3 — Investment Amount</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Enter the USD amount you wish to invest (minimum <b>${html.escape(str(min_inv))}</b>, "
        f"fixed duration: <b>{INVESTMENT_DURATION_MONTHS} months</b>):\n\n"
        "<i>Example: 250</i>",
        parse_mode=ParseMode.HTML,
    )
    return INV_APP_AMOUNT


async def inv_receive_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    bot_mod = _get_bot_helpers()
    message = update.effective_message
    raw = (message.text or "").replace(",", "").replace("$", "").strip()
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        await message.reply_text("❌ Please enter a valid numeric USD amount (e.g., 250).")
        return INV_APP_AMOUNT

    db = bot_mod.get_db(context)
    min_raw = await db.get_setting("minimum_investment", str(INVESTMENT_MIN_USD))
    try:
        min_amt = Decimal(min_raw)
    except InvalidOperation:
        min_amt = INVESTMENT_MIN_USD

    if amount < min_amt:
        await message.reply_text(
            f"❌ Minimum investment amount is <b>${min_amt}</b>. Please enter ${min_amt} or higher.",
            parse_mode=ParseMode.HTML,
        )
        return INV_APP_AMOUNT

    app_data = context.user_data.setdefault("inv_application", {})
    app_data["investment_amount"] = str(amount)

    await message.reply_text(
        "<b>Step 3 of 3 — Investor KYC Details</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Please provide your KYC details in one message using this format:\n"
        "<code>Country | Email | Phone | ID Type &amp; ID Number</code>\n\n"
        "<i>Example: Nigeria | john@example.com | +2348012345678 | NIN 12345678901</i>\n\n"
        "🔒 <i>Your KYC details are encrypted at rest and never shared with third parties. "
        "Do not send passwords, PINs, or wallet private keys.</i>",
        parse_mode=ParseMode.HTML,
    )
    return INV_KYC_DETAILS


async def inv_receive_kyc_and_proceed_to_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Encrypt & save KYC details, then transition into the unified payment details screen."""
    bot_mod = _get_bot_helpers()
    message = update.effective_message
    raw_kyc = bot_mod.clip(message.text or "", 400)
    if len(raw_kyc) < 8 or bot_mod.FORBIDDEN_SECRET_RE.search(raw_kyc):
        await message.reply_text(
            "❌ Please enter valid KYC information (Country, Email, Phone, ID Type & Number) without passwords or private keys."
        )
        return INV_KYC_DETAILS

    app_data = context.user_data.pop("inv_application", None)
    if not app_data:
        await message.reply_text("Session expired. Please restart from /menu.")
        return ConversationHandler.END

    user = update.effective_user
    db = bot_mod.get_db(context)
    settings = bot_mod.get_settings(context)
    now = _utc_now()

    enc_key = getattr(settings, "data_encryption_key", "") or settings.referral_secret
    kyc_payload = {
        "full_name": app_data["full_name"],
        "raw_kyc": raw_kyc,
        "submitted_at": now.isoformat(),
    }
    encrypted_kyc = encrypt_json(kyc_payload, enc_key)

    await db.users.update_one(
        {"telegram_id": user.id},
        {
            "$set": {
                "full_name": app_data["full_name"],
                "kyc_status": "submitted",
                "encrypted_kyc": encrypted_kyc,
                "kyc_submitted_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )

    payment_info = await bot_mod.get_service_payment_info(
        context,
        "private",
        investment_amount=app_data["investment_amount"],
        duration="3m",
    )

    context.user_data["registration"] = {
        "service": "private",
        "full_name": app_data["full_name"],
        "investment_amount": app_data["investment_amount"],
        "duration_key": "3m",
        "duration": "3 months",
        "proposed_return": "200% performance objective (not guaranteed; 45% max drawdown)",
        "consent_reference": app_data.get("consent_reference"),
        "kyc_encrypted_ref": True,
        "kyc_summary_masked": mask_sensitive(raw_kyc, visible=6),
        "payment_info": payment_info,
        "payment_method": "crypto",
    }

    text, keyboard = bot_mod.render_crypto_payment_screen(payment_info, track="standard")
    header = (
        "✅ <b>Application &amp; KYC Saved Securely</b>\n"
        f"• <b>Legal Consent Ref:</b> <code>{html.escape(str(app_data.get('consent_reference') or 'Recorded'))}</code>\n"
        f"• <b>Principal:</b> ${html.escape(str(app_data['investment_amount']))} USD | <b>Term:</b> 3 Months\n\n"
    )
    await message.reply_text(
        header + text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    return bot_mod.PAYMENT_DETAILS


async def activate_investor_record(
    db: Any,
    submission: dict[str, Any],
    verified_by: int | str = "admin",
) -> dict[str, Any]:
    """Issue unique Investor ID, set commencement & maturity dates (+90 days), and save investment."""
    now = _utc_now()
    telegram_id = submission["telegram_id"]
    user_doc = await db.users.find_one({"telegram_id": telegram_id})
    investor_id = (user_doc or {}).get("investor_id")
    if not investor_id:
        investor_id = await db.next_sequence_id("PWN-INV", "investor_id", width=5)

    member_id = await db.ensure_member_id(telegram_id)
    commencement_date = now
    maturity_date = now + timedelta(days=INVESTMENT_DURATION_DAYS)
    amount = str(submission.get("selected_plan", {}).get("investment_amount") or submission.get("amount") or "100")

    inv_doc = {
        "investor_id": investor_id,
        "member_id": member_id,
        "telegram_id": telegram_id,
        "telegram_username": submission.get("telegram_username"),
        "full_name": submission.get("full_name") or (user_doc.get("full_name") if user_doc else ""),
        "payment_reference": submission["reference"],
        "consent_reference": submission.get("consent_reference"),
        "amount": amount,
        "currency": submission.get("currency", "USDT"),
        "duration_months": INVESTMENT_DURATION_MONTHS,
        "performance_objective": INVESTMENT_PERFORMANCE_OBJECTIVE,
        "max_drawdown_threshold": INVESTMENT_MAX_DRAWDOWN,
        "commencement_date": commencement_date,
        "maturity_date": maturity_date,
        "status": "active",
        "reports_sent_count": 0,
        "last_report_at": None,
        "maturity_statement_sent": False,
        "activated_by": verified_by,
        "created_at": now,
        "updated_at": now,
    }
    await db.investments.update_one(
        {"investor_id": investor_id},
        {"$set": inv_doc},
        upsert=True,
    )
    await db.users.update_one(
        {"telegram_id": telegram_id},
        {
            "$set": {
                "investor_id": investor_id,
                "member_id": member_id,
                "investor_status": "active",
                "investor_details": {
                    "investor_id": investor_id,
                    "reference": submission["reference"],
                    "amount": amount,
                    "duration": "3 months",
                    "proposed_return": "200% performance objective (not guaranteed)",
                    "max_drawdown": INVESTMENT_MAX_DRAWDOWN,
                    "start_date": commencement_date,
                    "maturity_date": maturity_date,
                },
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return inv_doc


# --- Admin Scoped Investor Report Dispatch (/investorreport) ---
async def admin_investor_report_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Admin-only slash command to send a Biweekly Report or Final Maturity Statement to a specific Investor ID."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return ConversationHandler.END

    context.user_data.pop("inv_report_draft", None)
    text = (
        "📊 <b>SEND INDIVIDUAL INVESTOR REPORT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Enter the target <b>Investor ID</b> (e.g., <code>PWN-INV-00001</code>) or numeric Telegram ID:\n\n"
        "<i>The bot will validate whether the investor's profile is ACTIVE or INACTIVE before composing the report.</i>\n"
        "<i>Send /cancel to abort.</i>"
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML)
    else:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)
    return INV_REPORT_ID_INPUT


async def receive_investor_report_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Look up and validate the Investor ID (active vs inactive/matured)."""
    bot_mod = _get_bot_helpers()
    message = update.effective_message
    raw_id = (message.text or "").strip().upper()
    db = bot_mod.get_db(context)

    inv_doc = await db.investments.find_one({"investor_id": raw_id})
    if not inv_doc and raw_id.isdigit():
        inv_doc = await db.investments.find_one({"telegram_id": int(raw_id)})

    if not inv_doc:
        # Fallback check on users collection in case of legacy investor
        user_doc = await db.users.find_one({"investor_id": raw_id})
        if not user_doc and raw_id.isdigit():
            user_doc = await db.users.find_one({"telegram_id": int(raw_id)})
        if user_doc and (user_doc.get("investor_id") or user_doc.get("investor_status")):
            inv_doc = {
                "investor_id": user_doc.get("investor_id") or f"TG-{user_doc['telegram_id']}",
                "telegram_id": user_doc["telegram_id"],
                "full_name": user_doc.get("full_name") or user_doc.get("telegram_display_name") or "Investor",
                "telegram_username": user_doc.get("username"),
                "amount": (user_doc.get("investor_details") or {}).get("amount", "N/A"),
                "status": user_doc.get("investor_status", "inactive"),
                "commencement_date": (user_doc.get("investor_details") or {}).get("start_date"),
                "maturity_date": (user_doc.get("investor_details") or {}).get("maturity_date"),
            }

    if not inv_doc:
        await message.reply_text(
            f"❌ No investor found matching <code>{html.escape(raw_id)}</code>.\n\n"
            "Please check the Investor ID (e.g., <code>PWN-INV-00001</code>) and try again, or send /cancel.",
            parse_mode=ParseMode.HTML,
        )
        return INV_REPORT_ID_INPUT

    # Auto-detect if 3-month maturity has passed
    now = _utc_now()
    status = str(inv_doc.get("status") or "inactive").lower()
    mat = inv_doc.get("maturity_date")
    if isinstance(mat, datetime):
        if mat.tzinfo is None:
            mat = mat.replace(tzinfo=timezone.utc)
        mat_str = mat.strftime("%Y-%m-%d")
        is_past_maturity = mat <= now
    else:
        mat_str = "N/A"
        is_past_maturity = False

    comm = inv_doc.get("commencement_date")
    comm_str = comm.strftime("%Y-%m-%d") if isinstance(comm, datetime) else "N/A"

    is_active = status == "active"
    status_display = "🟢 ACTIVE" if is_active else f"🔴 INACTIVE ({status.upper()})"
    warning_line = ""
    if not is_active:
        warning_line = "\n⚠️ <b>Notice:</b> This investor profile is currently <b>INACTIVE</b>. You may still send a final statement or cancel."
    elif is_past_maturity:
        warning_line = "\n⏰ <b>Notice:</b> This investment has reached/passed its 3-month maturity date."

    context.user_data["inv_report_draft"] = {
        "investor_id": inv_doc["investor_id"],
        "telegram_id": inv_doc["telegram_id"],
        "full_name": inv_doc.get("full_name") or "Investor",
        "telegram_username": inv_doc.get("telegram_username"),
        "status": status,
        "is_active": is_active,
        "amount": inv_doc.get("amount", "N/A"),
        "commencement_str": comm_str,
        "maturity_str": mat_str,
    }

    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📊 Biweekly Performance Report", callback_data="invrep:type:biweekly")],
            [InlineKeyboardButton("📄 Final Maturity Statement", callback_data="invrep:type:maturity")],
            [InlineKeyboardButton("📩 Custom Investor Notice", callback_data="invrep:type:notice")],
            [InlineKeyboardButton("❌ Cancel", callback_data="invrep:cancel", style="danger")],
        ]
    )
    await message.reply_text(
        "✅ <b>INVESTOR PROFILE VALIDATED</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Investor ID:</b> <code>{html.escape(str(inv_doc['investor_id']))}</code>\n"
        f"• <b>Name:</b> {html.escape(str(inv_doc.get('full_name') or 'N/A'))}\n"
        f"• <b>Telegram ID:</b> <code>{inv_doc['telegram_id']}</code>\n"
        f"• <b>Principal:</b> ${html.escape(str(inv_doc.get('amount', 'N/A')))} USD\n"
        f"• <b>Commencement:</b> {comm_str} | <b>Maturity:</b> {mat_str}\n"
        f"• <b>Profile Status:</b> {status_display}"
        f"{warning_line}\n\n"
        "<b>Select the report type to compose:</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return INV_REPORT_TYPE_SELECT


async def receive_investor_report_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    if query.data == "invrep:cancel":
        context.user_data.pop("inv_report_draft", None)
        await query.edit_message_text("❌ Investor report cancelled.")
        return ConversationHandler.END

    report_type = query.data.split(":", 2)[2]
    draft = context.user_data.get("inv_report_draft")
    if not draft:
        await query.edit_message_text("Session expired. Run /investorreport again.")
        return ConversationHandler.END

    type_titles = {
        "biweekly": "BIWEEKLY INVESTMENT PERFORMANCE REPORT",
        "maturity": "FINAL INVESTMENT MATURITY STATEMENT",
        "notice": "INVESTOR PORTFOLIO UPDATE",
    }
    draft["report_type"] = report_type
    draft["report_title"] = type_titles.get(report_type, "INVESTOR REPORT")

    await query.edit_message_text(
        f"✍️ <b>COMPOSE {html.escape(draft['report_title'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Recipient:</b> {html.escape(draft['full_name'])} (<code>{html.escape(draft['investor_id'])}</code>)\n\n"
        "Type the report content / figures below (you will see a full preview before sending).\n\n"
        "<i>Send /cancel to abort.</i>",
        parse_mode=ParseMode.HTML,
    )
    return INV_REPORT_BODY_INPUT


def format_investor_report_message(draft: dict[str, Any], body: str, ref: str, sent_at: datetime) -> str:
    icon = "📄" if draft.get("report_type") == "maturity" else "📊"
    return (
        f"{icon} <b>PAWNS — {html.escape(draft.get('report_title', 'INVESTOR REPORT'))}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Investor ID:</b> <code>{html.escape(str(draft['investor_id']))}</code>\n"
        f"<b>Investor:</b> {html.escape(str(draft['full_name']))}\n"
        f"<b>Report Ref:</b> <code>{html.escape(ref)}</code>\n"
        f"<b>Date:</b> {sent_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{html.escape(body)}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>Disclaimer: Performance objectives are not guaranteed returns. Issued by PAWNS Portfolio Administration.</i>"
    )


async def receive_investor_report_body(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    body = (message.text or "").strip()
    if len(body) < 3:
        await message.reply_text("❌ Report message is too short. Please enter the report content:")
        return INV_REPORT_BODY_INPUT

    draft = context.user_data.get("inv_report_draft")
    if not draft:
        await message.reply_text("Session expired. Run /investorreport again.")
        return ConversationHandler.END

    bot_mod = _get_bot_helpers()
    ref = bot_mod.make_reference("IREP")
    now = _utc_now()
    draft["body"] = body
    draft["reference"] = ref

    formatted_preview = format_investor_report_message(draft, body, ref, now)
    status_badge = "ACTIVE ✅" if draft.get("is_active") else f"INACTIVE ({str(draft.get('status')).upper()}) ⚠️"

    preview_wrapper = (
        "👁 <b>INVESTOR REPORT PREVIEW</b>\n"
        f"<b>To:</b> {html.escape(draft['full_name'])} | <code>{html.escape(draft['investor_id'])}</code> "
        f"(TG: <code>{draft['telegram_id']}</code>)\n"
        f"<b>Profile Status:</b> {status_badge}\n"
        "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄\n\n"
        f"{formatted_preview}\n\n"
        "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄\n"
        "Confirm delivery to this investor?"
    )

    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Confirm & Send Report", callback_data="invrep:confirm", style="success")],
            [InlineKeyboardButton("❌ Cancel", callback_data="invrep:cancel", style="danger")],
        ]
    )
    await message.reply_text(preview_wrapper, parse_mode=ParseMode.HTML, reply_markup=kb)
    return INV_REPORT_CONFIRM


async def confirm_investor_report_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    await query.answer()

    if query.data == "invrep:cancel":
        context.user_data.pop("inv_report_draft", None)
        await query.edit_message_text("❌ Investor report delivery cancelled.")
        return ConversationHandler.END

    draft = context.user_data.pop("inv_report_draft", None)
    if not draft:
        await query.edit_message_text("Session expired. Run /investorreport again.")
        return ConversationHandler.END

    db = bot_mod.get_db(context)
    now = _utc_now()
    admin_user = update.effective_user
    ref = draft["reference"]
    formatted_msg = format_investor_report_message(draft, draft["body"], ref, now)

    delivered = False
    error_detail = ""
    try:
        await context.bot.send_message(
            chat_id=draft["telegram_id"],
            text=formatted_msg,
            parse_mode=ParseMode.HTML,
        )
        delivered = True
    except TelegramError as exc:
        error_detail = str(exc)
        LOGGER.warning("Could not deliver investor report %s to %s: %s", ref, draft["telegram_id"], exc)

    report_doc = {
        "reference": ref,
        "investor_id": draft["investor_id"],
        "telegram_id": draft["telegram_id"],
        "full_name": draft["full_name"],
        "report_type": draft["report_type"],
        "report_title": draft["report_title"],
        "body": draft["body"],
        "sent_by": admin_user.id if admin_user else None,
        "delivered": delivered,
        "error": error_detail,
        "delivered_at": now if delivered else None,
        "created_at": now,
    }
    await db.investor_reports.insert_one(report_doc)

    if delivered:
        inv_update: dict[str, Any] = {
            "last_report_at": now,
            "last_report_type": draft["report_type"],
            "updated_at": now,
        }
        if draft["report_type"] == "maturity":
            inv_update["maturity_statement_sent"] = True
            inv_update["status"] = "matured"
            await db.users.update_one(
                {"telegram_id": draft["telegram_id"]},
                {"$set": {"investor_status": "matured", "updated_at": now}},
            )
        await db.investments.update_one(
            {"investor_id": draft["investor_id"]},
            {"$set": inv_update, "$inc": {"reports_sent_count": 1}},
        )

    await db.audit.insert_one(
        {
            "action": "investor_report_dispatched",
            "reference": ref,
            "investor_id": draft["investor_id"],
            "report_type": draft["report_type"],
            "delivered": delivered,
            "admin_id": admin_user.id if admin_user else None,
            "created_at": now,
        }
    )

    if delivered:
        await query.edit_message_text(
            "✅ <b>Investor Report Delivered!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Ref:</b> <code>{ref}</code>\n"
            f"• <b>Investor ID:</b> <code>{html.escape(draft['investor_id'])}</code>\n"
            f"• <b>Type:</b> {html.escape(draft['report_title'])}\n"
            + ("• <b>Status Updated:</b> <code>MATURED</code>\n" if draft["report_type"] == "maturity" else ""),
            parse_mode=ParseMode.HTML,
        )
    else:
        await query.edit_message_text(
            f"⚠️ <b>Report Saved, But Telegram Delivery Failed</b>\n\n"
            f"Error: <code>{html.escape(error_detail)}</code>",
            parse_mode=ParseMode.HTML,
        )
    return ConversationHandler.END

