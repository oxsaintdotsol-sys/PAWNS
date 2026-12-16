"""Upgraded PAWNS Admin Dashboard, Payment History, CSV /report Exports, and /override Suite."""

from __future__ import annotations

import csv
import html
import io
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from pawns_bot.academy import activate_academy_student
from pawns_bot.access_manager import (
    get_room_chat_id,
    provision_room_links_for_service,
    revoke_room_access,
    rooms_for_service,
)
from pawns_bot.affiliate import AFFILIATE_PARTNERS
from pawns_bot.investment import is_investment_enabled
from pawns_bot.signals import activate_signal_subscription

LOGGER = logging.getLogger("PAWNS.AdminDashboard")

VERIFIED_STATUSES = ["VERIFIED ✅", "Verified"]
PENDING_STATUSES = ["PENDING", "Under Review"]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_bot_helpers():
    import pawnstrading_bot as bot_mod
    return bot_mod


def _to_decimal(val: Any) -> Decimal:
    try:
        return Decimal(str(val or "0"))
    except InvalidOperation:
        return Decimal("0")


async def collect_dashboard_metrics(db: Any, context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    """Compute all Admin Dashboard KPIs cleanly across MongoDB or InMemory collections."""
    now = _utc_now()

    total_members = await db.users.count_documents({})
    total_academy = await db.academy_enrollments.count_documents({"status": "active"})
    if total_academy == 0:
        total_academy = await db.users.count_documents({"academy.status": "active"})

    active_crypto = 0
    active_forex = 0
    active_complete = 0
    expired_subs = 0

    async for sub in db.subscriptions.find({}):
        st = str(sub.get("status") or "").lower()
        svc = str(sub.get("service") or "").lower()
        exp = sub.get("expires_at")
        is_expired_by_time = False
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            is_expired_by_time = exp <= now

        if st == "expired" or (st == "active" and is_expired_by_time):
            expired_subs += 1
        elif st == "active":
            if svc == "signals_complete":
                active_complete += 1
            elif svc in {"signals_crypto", "crypto"}:
                active_crypto += 1
            elif svc in {"signals_forex", "forex_live", "forex_prop"}:
                active_forex += 1

    # Affiliate stats
    aff_verified = await db.affiliate_submissions.count_documents({"status": "verified"})
    aff_pending = await db.affiliate_submissions.count_documents({"status": "pending"})
    aff_rejected = await db.affiliate_submissions.count_documents({"status": "rejected"})
    # Include legacy bingx verified users
    legacy_bingx = await db.users.count_documents({"bingx_verified": True})

    # Payment & Recorded Volume Summary by Product (bot-recorded verified plan totals)
    pending_payments = await db.submissions.count_documents({"payment_status": {"$in": PENDING_STATUSES}})
    verified_payments = await db.submissions.count_documents({"payment_status": {"$in": VERIFIED_STATUSES}})
    rejected_payments = await db.submissions.count_documents({"payment_status": {"$in": ["REJECTED", "Rejected"]}})

    volume_by_product: dict[str, Decimal] = {
        "academy": Decimal("0"),
        "signals_crypto": Decimal("0"),
        "signals_forex": Decimal("0"),
        "signals_complete": Decimal("0"),
        "signals_upgrade": Decimal("0"),
        "private": Decimal("0"),
        "other": Decimal("0"),
    }
    count_by_product: dict[str, int] = {k: 0 for k in volume_by_product}

    async for sub in db.submissions.find({"payment_status": {"$in": VERIFIED_STATUSES}}):
        svc = str(sub.get("service") or "other").lower()
        amt = _to_decimal(sub.get("amount"))
        if sub.get("is_upgrade"):
            bucket = "signals_upgrade"
        elif svc == "academy":
            bucket = "academy"
        elif svc in {"signals_crypto", "crypto"}:
            bucket = "signals_crypto"
        elif svc in {"signals_forex", "forex_live", "forex_prop"}:
            bucket = "signals_forex"
        elif svc == "signals_complete":
            bucket = "signals_complete"
        elif svc == "private":
            bucket = "private"
        else:
            bucket = "other"
        volume_by_product[bucket] += amt
        count_by_product[bucket] += 1

    # Investment & reporting stats
    inv_total = await db.investments.count_documents({})
    inv_active = await db.investments.count_documents({"status": "active"})
    inv_matured = await db.investments.count_documents({"status": "matured"})
    inv_reports_sent = await db.investor_reports.count_documents({"delivered": True})
    inv_enabled = await is_investment_enabled(context)

    return {
        "total_members": total_members,
        "total_academy": total_academy,
        "active_crypto": active_crypto,
        "active_forex": active_forex,
        "active_complete": active_complete,
        "expired_subs": expired_subs,
        "aff_verified": max(aff_verified, legacy_bingx),
        "aff_pending": aff_pending,
        "aff_rejected": aff_rejected,
        "pending_payments": pending_payments,
        "verified_payments": verified_payments,
        "rejected_payments": rejected_payments,
        "volume_by_product": volume_by_product,
        "count_by_product": count_by_product,
        "inv_total": inv_total,
        "inv_active": inv_active,
        "inv_matured": inv_matured,
        "inv_reports_sent": inv_reports_sent,
        "inv_enabled": inv_enabled,
    }


async def render_admin_stats_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comprehensive /stats & Admin Dashboard Overview."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    db = bot_mod.get_db(context)
    m = await collect_dashboard_metrics(db, context)
    storage_desc = (
        f"🟢 MongoDB (<code>{db.db.name}</code>)"
        if not db.is_memory_mode and db.client
        else "🔴 IN-MEMORY (Test/RAM)"
    )

    v = m["volume_by_product"]
    c = m["count_by_product"]
    total_recorded = sum(v.values(), Decimal("0"))
    inv_gate = "🟢 ENABLED" if m["inv_enabled"] else "🔒 DISABLED"

    text = (
        "📊 <b>PAWNS ADMIN DASHBOARD — OVERVIEW</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Storage:</b> {storage_desc}\n"
        f"• <b>Total Registered Members:</b> <b>{m['total_members']}</b>\n"
        f"• <b>Total Academy Students:</b> <b>{m['total_academy']}</b>\n\n"
        "<b>📈 Signals Subscriptions:</b>\n"
        f"• Active Crypto Subscribers: <b>{m['active_crypto']}</b>\n"
        f"• Active Forex Subscribers: <b>{m['active_forex']}</b>\n"
        f"• Active Complete Package: <b>{m['active_complete']}</b>\n"
        f"• Expired Subscriptions: <b>{m['expired_subs']}</b>\n\n"
        "<b>🔗 Affiliate Registrations:</b>\n"
        f"• Verified: <b>{m['aff_verified']}</b> | Pending: <b>{m['aff_pending']}</b> | Rejected: <b>{m['aff_rejected']}</b>\n\n"
        "<b>💳 Payments &amp; Recorded Approved Totals:</b>\n"
        f"• Pending: <b>{m['pending_payments']}</b> | Verified: <b>{m['verified_payments']}</b> | Rejected: <b>{m['rejected_payments']}</b>\n"
        f"• Academy: ${v['academy']:.2f} ({c['academy']})\n"
        f"• Crypto Signals: ${v['signals_crypto']:.2f} ({c['signals_crypto']})\n"
        f"• Forex Signals: ${v['signals_forex']:.2f} ({c['signals_forex']})\n"
        f"• Complete Package: ${v['signals_complete']:.2f} ({c['signals_complete']})\n"
        f"• Upgrades: ${v['signals_upgrade']:.2f} ({c['signals_upgrade']})\n"
        f"• <b>Total Bot-Recorded Verified Volume:</b> <b>${total_recorded:.2f}</b>\n"
        "<i>(Note: Reflects bot-recorded approved plan amounts only — not reconciled exchange/bank accounting.)</i>\n\n"
        "<b>💼 PAWNS Investment:</b>\n"
        f"• Onboarding Gate: {inv_gate}\n"
        f"• Investors: <b>{m['inv_active']}</b> Active / <b>{m['inv_matured']}</b> Matured ({m['inv_total']} total)\n"
        f"• Individual Reports Dispatched: <b>{m['inv_reports_sent']}</b>"
    )

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💳 Payment History", callback_data="admin:payments:0"),
                InlineKeyboardButton("💼 Investment Desk", callback_data="admin:investments"),
            ],
            [
                InlineKeyboardButton("📥 Export CSV Reports", callback_data="admin:reports_menu"),
                InlineKeyboardButton("🔄 Refresh", callback_data="admin:stats"),
            ],
            [InlineKeyboardButton("⬅️ Back to Admin Panel", callback_data="admin:menu")],
        ]
    )
    await bot_mod.send_or_edit(update, text, kb)


async def render_admin_payment_history(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    """Paginated payment history viewer for administrators."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    db = bot_mod.get_db(context)
    page_size = 8
    page = max(0, page)
    all_subs = await db.submissions.find({}).sort("created_at", -1).to_list(length=500)
    total = len(all_subs)
    start = page * page_size
    chunk = all_subs[start : start + page_size]

    lines = [
        f"💳 <b>PAYMENT HISTORY</b> (Showing {start + 1 if chunk else 0}–{start + len(chunk)} of {total})",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not chunk:
        lines.append("<i>No payment submissions recorded yet.</i>")
    else:
        for sub in chunk:
            ref = sub.get("reference", "N/A")
            svc = sub.get("service_name") or sub.get("service", "N/A")
            amt = sub.get("amount", "0")
            status = sub.get("payment_status", "PENDING")
            method = sub.get("payment_method", "crypto")
            uname = sub.get("telegram_username")
            who = f"@{uname}" if uname else f"ID:{sub.get('telegram_id')}"
            dt = sub.get("created_at")
            dt_str = dt.strftime("%m-%d %H:%M") if isinstance(dt, datetime) else ""
            lines.append(
                f"• <code>{ref}</code> | <b>{html.escape(str(status))}</b>\n"
                f"  {html.escape(str(svc))} | ${html.escape(str(amt))} ({html.escape(str(method))}) | {html.escape(who)} {dt_str}"
            )

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"admin:payments:{page - 1}"))
    if start + page_size < total:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"admin:payments:{page + 1}"))

    rows: list[list[InlineKeyboardButton]] = []
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("📥 Download Payments CSV", callback_data="admin:csv:payments")])
    rows.append([InlineKeyboardButton("⬅️ Back to Dashboard", callback_data="admin:stats")])

    await bot_mod.send_or_edit(update, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_admin_investment_desk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """View investment gate status, investor list, and individual reporting status."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    db = bot_mod.get_db(context)
    enabled = await is_investment_enabled(context)
    investors = await db.investments.find({}).sort("created_at", -1).to_list(length=15)
    consents_count = await db.legal_consents.count_documents({})

    lines = [
        "💼 <b>INVESTMENT &amp; REPORTING STATUS</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Onboarding Gate:</b> {'🟢 ENABLED' if enabled else '🔒 DISABLED (Default)'}",
        f"• <b>Recorded Legal Consents:</b> {consents_count}",
        f"• <b>Total Investors Recorded:</b> {len(investors)}\n",
    ]
    if not investors:
        lines.append("<i>No active or historical investment records yet.</i>")
    else:
        for inv in investors:
            iid = inv.get("investor_id", "N/A")
            name = inv.get("full_name", "Investor")
            amt = inv.get("amount", "0")
            st = str(inv.get("status", "active")).upper()
            rcnt = inv.get("reports_sent_count", 0)
            last_r = inv.get("last_report_at")
            last_str = last_r.strftime("%Y-%m-%d") if isinstance(last_r, datetime) else "None"
            mat = inv.get("maturity_date")
            mat_str = mat.strftime("%Y-%m-%d") if isinstance(mat, datetime) else "N/A"
            lines.append(
                f"• <code>{html.escape(str(iid))}</code> | <b>{html.escape(str(name))}</b> | ${html.escape(str(amt))}\n"
                f"  Status: <code>{st}</code> | Maturity: {mat_str} | Reports: {rcnt} (Last: {last_str})"
            )

    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔐 Toggle Investment Gate", callback_data="admin:inv_toggle:menu")],
            [InlineKeyboardButton("📊 Send Individual Report (/investorreport)", callback_data="admin:inv_report_start")],
            [InlineKeyboardButton("📥 Export Investments CSV", callback_data="admin:csv:investments")],
            [InlineKeyboardButton("⬅️ Back to Dashboard", callback_data="admin:stats")],
        ]
    )
    await bot_mod.send_or_edit(update, "\n".join(lines), kb)


# --- Working /report CSV Export Command ---
async def admin_report_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /report command and Admin CSV export menu."""
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    text = (
        "📥 <b>PAWNS CSV DATA EXPORTS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Select a dataset below to generate and download a fresh CSV export:"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👥 Members CSV", callback_data="admin:csv:members"),
                InlineKeyboardButton("🎓 Academy Students CSV", callback_data="admin:csv:academy"),
            ],
            [
                InlineKeyboardButton("📈 Subscriptions CSV", callback_data="admin:csv:subscriptions"),
                InlineKeyboardButton("💳 Payments CSV", callback_data="admin:csv:payments"),
            ],
            [
                InlineKeyboardButton("🔗 Affiliates CSV", callback_data="admin:csv:affiliates"),
                InlineKeyboardButton("💼 Investments CSV", callback_data="admin:csv:investments"),
            ],
            [InlineKeyboardButton("⬅️ Back to Admin Panel", callback_data="admin:menu")],
        ]
    )
    await bot_mod.send_or_edit(update, text, kb)


async def generate_csv_bytes(db: Any, dataset: str) -> tuple[str, bytes]:
    """Generate a UTF-8 CSV file in memory for the requested admin dataset."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    stamp = _utc_now().strftime("%Y%m%d_%H%M")

    if dataset == "members":
        writer.writerow(["member_id", "telegram_id", "username", "full_name", "student_id", "investor_id", "is_paid_customer", "registered_at"])
        async for u in db.users.find({}):
            writer.writerow([
                u.get("member_id", ""),
                u.get("telegram_id", ""),
                u.get("username", ""),
                u.get("full_name") or u.get("telegram_display_name", ""),
                u.get("student_id", ""),
                u.get("investor_id", ""),
                u.get("is_paid_customer", False),
                u.get("registered_at", ""),
            ])
    elif dataset == "academy":
        writer.writerow(["student_id", "member_id", "telegram_id", "username", "full_name", "status", "payment_reference", "books_acknowledged", "activated_at"])
        async for e in db.academy_enrollments.find({}):
            writer.writerow([
                e.get("student_id", ""),
                e.get("member_id", ""),
                e.get("telegram_id", ""),
                e.get("telegram_username", ""),
                e.get("full_name", ""),
                e.get("status", ""),
                e.get("payment_reference", ""),
                e.get("books_acknowledged", ""),
                e.get("activated_at", ""),
            ])
    elif dataset == "subscriptions":
        writer.writerow(["reference", "telegram_id", "username", "service", "service_name", "status", "is_upgrade", "start_date", "expires_at"])
        async for s in db.subscriptions.find({}):
            writer.writerow([
                s.get("reference", ""),
                s.get("telegram_id", ""),
                s.get("telegram_username", ""),
                s.get("service", ""),
                s.get("service_name", ""),
                s.get("status", ""),
                s.get("is_upgrade", False),
                s.get("start_date", ""),
                s.get("expires_at", ""),
            ])
    elif dataset == "payments":
        writer.writerow(["reference", "telegram_id", "username", "service", "service_name", "amount", "currency", "payment_method", "payment_status", "txid_or_ref", "created_at"])
        async for p in db.submissions.find({}):
            writer.writerow([
                p.get("reference", ""),
                p.get("telegram_id", ""),
                p.get("telegram_username", ""),
                p.get("service", ""),
                p.get("service_name", ""),
                p.get("amount", ""),
                p.get("currency", ""),
                p.get("payment_method", ""),
                p.get("payment_status", ""),
                p.get("txid") or p.get("mexc_transfer_id") or "",
                p.get("created_at", ""),
            ])
    elif dataset == "affiliates":
        writer.writerow(["reference", "member_id", "telegram_id", "username", "partner_key", "proof_text", "status", "reviewed_by", "created_at"])
        async for a in db.affiliate_submissions.find({}):
            writer.writerow([
                a.get("reference", ""),
                a.get("member_id", ""),
                a.get("telegram_id", ""),
                a.get("telegram_username", ""),
                a.get("partner_key", ""),
                a.get("proof_text", ""),
                a.get("status", ""),
                a.get("reviewed_by", ""),
                a.get("created_at", ""),
            ])
    else:  # investments
        writer.writerow(["investor_id", "member_id", "telegram_id", "full_name", "amount", "status", "commencement_date", "maturity_date", "reports_sent_count", "last_report_at"])
        async for inv in db.investments.find({}):
            writer.writerow([
                inv.get("investor_id", ""),
                inv.get("member_id", ""),
                inv.get("telegram_id", ""),
                inv.get("full_name", ""),
                inv.get("amount", ""),
                inv.get("status", ""),
                inv.get("commencement_date", ""),
                inv.get("maturity_date", ""),
                inv.get("reports_sent_count", 0),
                inv.get("last_report_at", ""),
            ])

    return f"pawns_{dataset}_{stamp}.csv", buf.getvalue().encode("utf-8")


async def admin_csv_export_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    bot_mod = _get_bot_helpers()
    query = update.callback_query
    if not await bot_mod.require_admin(update, context):
        return

    dataset = query.data.split(":", 2)[2]
    await query.answer(f"Generating {dataset} CSV...")
    db = bot_mod.get_db(context)
    filename, data = await generate_csv_bytes(db, dataset)

    await context.bot.send_document(
        chat_id=update.effective_chat.id,
        document=InputFile(io.BytesIO(data), filename=filename),
        caption=f"📥 <b>PAWNS Export:</b> <code>{html.escape(filename)}</code>",
        parse_mode=ParseMode.HTML,
    )


# --- Manual Admin Override Command (/override) ---
async def admin_override_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Manual admin override for exceptional cases (logged to audit_log).

    Usage:
      /override academy <telegram_id> <reason>
      /override signal <telegram_id> <crypto|forex|complete> <days> <reason>
      /override revoke <telegram_id> <academy|crypto|forex|complete|all> <reason>
      /override affiliate <telegram_id> <academy|crypto|forex> <verified|waived|rejected> <reason>
      /override investor <investor_id> <active|inactive|matured> <reason>
    """
    bot_mod = _get_bot_helpers()
    if not await bot_mod.require_admin(update, context):
        return

    args = context.args or []
    if len(args) < 3:
        await update.effective_message.reply_text(
            "🛠 <b>MANUAL ADMIN OVERRIDE USAGE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "• <code>/override academy &lt;tg_id&gt; &lt;reason&gt;</code>\n"
            "• <code>/override signal &lt;tg_id&gt; &lt;crypto|forex|complete&gt; &lt;days&gt; &lt;reason&gt;</code>\n"
            "• <code>/override revoke &lt;tg_id&gt; &lt;academy|crypto|forex|complete|all&gt; &lt;reason&gt;</code>\n"
            "• <code>/override affiliate &lt;tg_id&gt; &lt;academy|crypto|forex&gt; &lt;verified|waived|rejected&gt; &lt;reason&gt;</code>\n"
            "• <code>/override investor &lt;investor_id&gt; &lt;active|inactive|matured&gt; &lt;reason&gt;</code>\n\n"
            "<i>All overrides require a reason and are permanently recorded in the audit log.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    action = args[0].lower()
    db = bot_mod.get_db(context)
    admin_user = update.effective_user
    now = _utc_now()

    if action == "academy":
        try:
            target_id = int(args[1])
        except ValueError:
            await update.effective_message.reply_text("❌ Telegram ID must be numeric.")
            return
        reason = " ".join(args[2:]).strip()
        ref = bot_mod.make_reference("OVR")
        user_doc = await db.users.find_one({"telegram_id": target_id}) or {}
        room_links = await provision_room_links_for_service(context, "academy", ref)
        invite_link = room_links.get("academy") or await bot_mod.get_link(context, "academy_room")
        enr = await activate_academy_student(
            db=db,
            telegram_id=target_id,
            full_name=user_doc.get("full_name") or user_doc.get("telegram_display_name") or f"User {target_id}",
            username=user_doc.get("username"),
            payment_reference=ref,
            invite_link=invite_link if bot_mod.is_http_url(invite_link) else None,
            activated_by=admin_user.id,
        )
        await db.audit.insert_one(
            {
                "action": "admin_override_academy",
                "reference": ref,
                "telegram_id": target_id,
                "student_id": enr["student_id"],
                "reason": reason,
                "admin_id": admin_user.id,
                "created_at": now,
            }
        )
        try:
            btns = []
            if bot_mod.is_http_url(invite_link):
                btns.append([InlineKeyboardButton("🚀 Join PAWNS Academy Room", url=invite_link)])
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    "🎓 <b>PAWNS Academy Access Activated (Admin Override)</b>\n\n"
                    f"<b>Student Registration ID:</b> <code>{enr['student_id']}</code>\n"
                    "Use /profile anytime to inspect your student credentials."
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(btns) if btns else None,
            )
        except TelegramError:
            pass
        await update.effective_message.reply_text(
            f"✅ <b>Override Applied: Academy Activated</b>\n"
            f"• User: <code>{target_id}</code>\n"
            f"• Student ID: <code>{enr['student_id']}</code>\n"
            f"• Reason: {html.escape(reason)}",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "signal":
        if len(args) < 5:
            await update.effective_message.reply_text(
                "Usage: <code>/override signal &lt;tg_id&gt; &lt;crypto|forex|complete&gt; &lt;days&gt; &lt;reason&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        try:
            target_id = int(args[1])
            days = int(args[3])
        except ValueError:
            await update.effective_message.reply_text("❌ Telegram ID and days must be numeric.")
            return
        plan_map = {
            "crypto": "signals_crypto",
            "forex": "signals_forex",
            "complete": "signals_complete",
        }
        plan_key = plan_map.get(args[2].lower())
        if not plan_key or days <= 0:
            await update.effective_message.reply_text("❌ Plan must be crypto, forex, or complete and days > 0.")
            return
        reason = " ".join(args[4:]).strip()
        ref = bot_mod.make_reference("OVR")
        user_doc = await db.users.find_one({"telegram_id": target_id}) or {}
        room_links = await provision_room_links_for_service(context, plan_key, ref)
        sub_doc = await activate_signal_subscription(
            db=db,
            submission={
                "reference": ref,
                "telegram_id": target_id,
                "telegram_username": user_doc.get("username"),
                "service": plan_key,
                "duration_key": f"{days}d",
                "track": "admin_override",
            },
            room_links=room_links,
            duration_days=days,
        )
        await db.audit.insert_one(
            {
                "action": "admin_override_signal",
                "reference": ref,
                "telegram_id": target_id,
                "service": plan_key,
                "days": days,
                "reason": reason,
                "admin_id": admin_user.id,
                "created_at": now,
            }
        )
        try:
            btns = [
                [InlineKeyboardButton(f"🚀 Join {rk.title()} Signals Room", url=url)]
                for rk, url in room_links.items()
                if bot_mod.is_http_url(url)
            ]
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    "📈 <b>PAWNS Signals Access Activated (Admin Override)</b>\n\n"
                    f"<b>Plan:</b> {html.escape(sub_doc['service_name'])}\n"
                    f"<b>Expires On:</b> {sub_doc['expires_at'].strftime('%Y-%m-%d %H:%M UTC')}"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(btns) if btns else None,
            )
        except TelegramError:
            pass
        await update.effective_message.reply_text(
            f"✅ <b>Override Applied: Signal Access Granted</b>\n"
            f"• User: <code>{target_id}</code> | Plan: <b>{plan_key}</b> ({days}d)\n"
            f"• Expires: <code>{sub_doc['expires_at'].strftime('%Y-%m-%d %H:%M UTC')}</code>\n"
            f"• Reason: {html.escape(reason)}",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "revoke":
        if len(args) < 4:
            await update.effective_message.reply_text(
                "Usage: <code>/override revoke &lt;tg_id&gt; &lt;academy|crypto|forex|complete|all&gt; &lt;reason&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        try:
            target_id = int(args[1])
        except ValueError:
            await update.effective_message.reply_text("❌ Telegram ID must be numeric.")
            return
        scope = args[2].lower()
        reason = " ".join(args[3:]).strip()
        rooms_to_kick: set[str] = set()

        if scope in {"academy", "all"}:
            await db.academy_enrollments.update_one(
                {"telegram_id": target_id},
                {"$set": {"status": "revoked", "revoked_at": now, "updated_at": now}},
            )
            await db.users.update_one(
                {"telegram_id": target_id},
                {"$set": {"academy.status": "revoked", "updated_at": now}},
            )
            rooms_to_kick.add("academy")

        if scope in {"crypto", "forex", "complete", "all"}:
            target_services = {
                "crypto": {"signals_crypto", "crypto"},
                "forex": {"signals_forex", "forex_live", "forex_prop"},
                "complete": {"signals_complete"},
                "all": {"signals_crypto", "signals_forex", "signals_complete", "crypto", "forex_live", "forex_prop"},
            }[scope]
            async for sub in db.subscriptions.find({"telegram_id": target_id, "status": "active"}):
                if sub.get("service") in target_services:
                    await db.subscriptions.update_one(
                        {"reference": sub["reference"]},
                        {"$set": {"status": "revoked", "revoked_at": now, "override_reason": reason, "updated_at": now}},
                    )
                    for rk in rooms_for_service(sub.get("service", "")):
                        rooms_to_kick.add(rk)

        kick_results: list[str] = []
        for rk in rooms_to_kick:
            chat_id = await get_room_chat_id(context, rk)
            if chat_id is not None:
                ok, detail = await revoke_room_access(context.bot, chat_id, target_id)
                kick_results.append(f"{rk}: {'removed' if ok else detail}")

        await db.audit.insert_one(
            {
                "action": "admin_override_revoke",
                "telegram_id": target_id,
                "scope": scope,
                "reason": reason,
                "kick_results": kick_results,
                "admin_id": admin_user.id,
                "created_at": now,
            }
        )
        await update.effective_message.reply_text(
            f"✅ <b>Override Applied: Access Revoked</b>\n"
            f"• User: <code>{target_id}</code> | Scope: <code>{scope}</code>\n"
            f"• Room Actions: {', '.join(kick_results) if kick_results else 'DB updated (no room chat IDs configured)'}\n"
            f"• Reason: {html.escape(reason)}",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "affiliate":
        if len(args) < 5:
            await update.effective_message.reply_text(
                "Usage: <code>/override affiliate &lt;tg_id&gt; &lt;academy|crypto|forex&gt; &lt;verified|waived|rejected&gt; &lt;reason&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        try:
            target_id = int(args[1])
        except ValueError:
            await update.effective_message.reply_text("❌ Telegram ID must be numeric.")
            return
        partner_key = args[2].lower()
        new_status = args[3].lower()
        if partner_key not in AFFILIATE_PARTNERS or new_status not in {"verified", "waived", "rejected"}:
            await update.effective_message.reply_text("❌ Invalid partner or status.")
            return
        reason = " ".join(args[4:]).strip()
        await db.users.update_one(
            {"telegram_id": target_id},
            {
                "$set": {
                    f"affiliates.{partner_key}.status": new_status,
                    f"affiliates.{partner_key}.override_reason": reason,
                    f"affiliates.{partner_key}.reviewed_by": admin_user.id,
                    f"affiliates.{partner_key}.reviewed_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
        )
        await db.audit.insert_one(
            {
                "action": "admin_override_affiliate",
                "telegram_id": target_id,
                "partner_key": partner_key,
                "new_status": new_status,
                "reason": reason,
                "admin_id": admin_user.id,
                "created_at": now,
            }
        )
        await update.effective_message.reply_text(
            f"✅ <b>Override Applied: Affiliate Status Updated</b>\n"
            f"• User: <code>{target_id}</code> | Partner: <code>{partner_key}</code> → <b>{new_status.upper()}</b>\n"
            f"• Reason: {html.escape(reason)}",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "investor":
        if len(args) < 4:
            await update.effective_message.reply_text(
                "Usage: <code>/override investor &lt;investor_id&gt; &lt;active|inactive|matured&gt; &lt;reason&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        inv_id = args[1].upper()
        new_status = args[2].lower()
        if new_status not in {"active", "inactive", "matured"}:
            await update.effective_message.reply_text("❌ Status must be active, inactive, or matured.")
            return
        reason = " ".join(args[3:]).strip()
        inv = await db.investments.find_one({"investor_id": inv_id})
        if not inv:
            await update.effective_message.reply_text(f"❌ Investor ID <code>{html.escape(inv_id)}</code> not found.", parse_mode=ParseMode.HTML)
            return
        await db.investments.update_one(
            {"investor_id": inv_id},
            {"$set": {"status": new_status, "override_reason": reason, "updated_at": now}},
        )
        await db.users.update_one(
            {"telegram_id": inv["telegram_id"]},
            {"$set": {"investor_status": new_status, "updated_at": now}},
        )
        await db.audit.insert_one(
            {
                "action": "admin_override_investor",
                "investor_id": inv_id,
                "new_status": new_status,
                "reason": reason,
                "admin_id": admin_user.id,
                "created_at": now,
            }
        )
        await update.effective_message.reply_text(
            f"✅ <b>Override Applied: Investor Status Updated</b>\n"
            f"• Investor ID: <code>{html.escape(inv_id)}</code> → <b>{new_status.upper()}</b>\n"
            f"• Reason: {html.escape(reason)}",
            parse_mode=ParseMode.HTML,
        )
        return

    await update.effective_message.reply_text("❌ Unknown override action. Run /override with no arguments to see usage.")

