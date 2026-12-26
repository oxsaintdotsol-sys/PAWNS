"""Comprehensive automated test suite for PAWNS Telegram Bot system updates:
- Hardened chain_verifier.py (USDT contract + amount checks)
- Security utilities (PII encryption at rest, legal document hashing)
- BingX internal transfer workaround & anti-replay
- Unified admin-confirmed Affiliate system & /profile command
- PAWNS Academy ($30, Student IDs, books link fallback to support)
- PAWNS Signals ($10/$15/$20, Individual->Complete difference upgrades, renewal stacking)
- Automated Telegram room access (ChatJoinRequest auto-approve/decline + auto-kick on expiry)
- PAWNS Investment (disabled by default, /toggleinvestment, green Accept legal consent, KYC, /investorreport)
- Admin Dashboard KPIs, /report CSV exports, and /override suite
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.ext import ConversationHandler

from chain_verifier import BSC_USDT_CONTRACT, TRON_USDT_CONTRACT, verify_on_chain
from pawnstrading_bot import (
    AWAIT_BINGX_INTERNAL_PROOF,
    SELECT_PAYMENT_METHOD,
    Database,
    Settings,
    admin_review_verify_entry,
    admin_submission_text,
    complete_payment_verification,
    get_service_payment_info,
    main_menu_keyboard,
    receive_bingx_internal_proof,
    receive_payment_button,
    render_crypto_payment_screen,
    run_subscription_expiry_check,
    utc_now,
)
from pawns_bot.academy import (
    academy_enroll_start,
    activate_academy_student,
    show_academy,
)
from pawns_bot.access_manager import handle_chat_join_request, user_has_active_room_access
from pawns_bot.admin_dashboard import (
    admin_override_cmd,
    collect_dashboard_metrics,
    generate_csv_bytes,
)
from pawns_bot.affiliate import (
    admin_affiliate_review,
    affiliate_start,
    get_user_affiliate_status,
    receive_affiliate_proof,
)
from pawns_bot.investment import (
    INV_AGREEMENT,
    INV_APP_FULL_NAME,
    INV_REPORT_BODY_INPUT,
    INV_REPORT_CONFIRM,
    INV_REPORT_ID_INPUT,
    INV_REPORT_TYPE_SELECT,
    activate_investor_record,
    admin_investor_report_start,
    admin_toggle_investment_callback,
    confirm_investor_report_send,
    inv_apply_start,
    inv_receive_consent,
    inv_receive_kyc_and_proceed_to_payment,
    is_investment_enabled,
    receive_investor_report_body,
    receive_investor_report_id,
    receive_investor_report_type,
)
from pawns_bot.profile import show_profile
from pawns_bot.security import decrypt_json, encrypt_json, hash_document_text
from pawns_bot.signals import (
    activate_signal_subscription,
    compute_upgrade_difference,
    signals_upgrade_start,
)


def make_settings(**overrides) -> Settings:
    base = dict(
        bot_token="123456:TESTTOKEN",
        mongodb_uri="",
        database_name="pawns_test",
        admin_chat_ids=(123456789,),
        referral_secret="super_secret_test_key_32_bytes!!",
        run_mode="polling",
        webhook_base_url="",
        webhook_path="telegram",
        webhook_secret="",
        port=8080,
        investment_wallet="TGJTYkkXpPg8Mi2jYLWFxx4YWSoVTY3tUs",
        trading_wallet="0x64df5b5dc83b78f2e8d0e22b33ee471848a89b67",
        investment_network="TRC20 / TRON",
        trading_network="BSC / BEP20",
        fee_crypto=Decimal("50"),
        fee_forex_live=Decimal("50"),
        fee_forex_prop=Decimal("50"),
        fee_synthetic=Decimal("20"),
        payment_instructions_investment="Send USDT TRC20.",
        payment_instructions_trading="Send USDT BEP20.",
        about_text="About PAWNS",
        terms_text="Terms",
        return_basis_text="Return basis",
        private_investment_enabled=False,
        minimum_investment=Decimal("100"),
        commission_percent=Decimal("10"),
        data_encryption_key="test_encryption_key_for_kyc_pii",
    )
    base.update(overrides)
    return Settings(**base)


class TestPAWNSSystemUpdate(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.settings = make_settings()
        self.db = Database(self.settings)
        self.context = MagicMock()
        self.context.application.bot_data = {
            "settings": self.settings,
            "db": self.db,
            "admin_ids": set(self.settings.admin_chat_ids),
        }
        self.context.user_data = {}
        self.context.args = []
        self.context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=100))
        self.context.bot.send_photo = AsyncMock(return_value=MagicMock(message_id=101))
        self.context.bot.send_document = AsyncMock(return_value=MagicMock(message_id=102))
        self.context.bot.edit_message_text = AsyncMock()
        self.context.bot.edit_message_caption = AsyncMock()
        self.context.bot.create_chat_invite_link = AsyncMock(
            return_value=MagicMock(invite_link="https://t.me/+JoinReqAutoLink")
        )
        self.context.bot.approve_chat_join_request = AsyncMock()
        self.context.bot.decline_chat_join_request = AsyncMock()
        self.context.bot.ban_chat_member = AsyncMock()
        self.context.bot.unban_chat_member = AsyncMock()
        self.context.application.bot = self.context.bot

    # 1. Hardened Chain Verifier & Security
    @patch("httpx.AsyncClient.post")
    async def test_chain_verifier_rejects_fake_token_and_underpayment(self, mock_post) -> None:
        wallet = "0x64df5b5dc83b78f2e8d0e22b33ee471848a89b67"
        to_topic = "0x" + "0" * 24 + wallet[2:].lower()

        # Fake ERC20 token contract
        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "result": {
                "status": "0x1",
                "logs": [
                    {
                        "address": "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
                        "topics": [
                            "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                            "0x" + "0" * 64,
                            to_topic,
                        ],
                        "data": hex(30 * 10**18),
                    }
                ],
            }
        }
        mock_post.return_value = fake_resp
        res_fake = await verify_on_chain("0x" + "a" * 64, "BSC / BEP20", wallet, Decimal("30"))
        self.assertEqual(res_fake.status, "mismatch")
        self.assertIn("non-USDT", res_fake.details)

        # Real USDT contract but underpayment ($5 instead of $30)
        under_resp = MagicMock(status_code=200)
        under_resp.json.return_value = {
            "result": {
                "status": "0x1",
                "logs": [
                    {
                        "address": BSC_USDT_CONTRACT,
                        "topics": [
                            "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                            "0x" + "0" * 64,
                            to_topic,
                        ],
                        "data": hex(5 * 10**18),
                    }
                ],
            }
        }
        mock_post.return_value = under_resp
        res_under = await verify_on_chain("0x" + "b" * 64, "BSC / BEP20", wallet, Decimal("30"))
        self.assertEqual(res_under.status, "mismatch")
        self.assertIn("Underpayment", res_under.details)

    async def test_security_encryption_and_atomic_ids(self) -> None:
        payload = {"full_name": "Jane Doe", "id_number": "NIN-99887766"}
        token = encrypt_json(payload, "my_strong_key")
        self.assertTrue(token.startswith("v1:"))
        self.assertNotIn("NIN-99887766", token)
        self.assertEqual(decrypt_json(token, "my_strong_key"), payload)

        with self.assertRaises(ValueError):
            decrypt_json(token, "wrong_key")

        # Atomic sequential IDs
        id1 = await self.db.next_sequence_id("PWN-ACA", "academy_student_id")
        id2 = await self.db.next_sequence_id("PWN-ACA", "academy_student_id")
        self.assertEqual(id1, "PWN-ACA-00001")
        self.assertEqual(id2, "PWN-ACA-00002")

        # Document hash determinism
        self.assertEqual(hash_document_text("Agreement v1"), hash_document_text("  Agreement v1  "))

    async def test_sync_paid_users_does_not_duplicate_history(self) -> None:
        sub = {
            "reference": "BM-20261216-DEDUP001",
            "telegram_id": 5001,
            "service": "academy",
            "amount": "30",
            "payment_status": "VERIFIED ✅",
            "admin_verification_status": {"reviewed_by": 123456789},
        }
        await self.db.submissions.insert_one(sub)
        await self.db.sync_paid_users_from_submissions()
        await self.db.sync_paid_users_from_submissions()
        paid_doc = await self.db.paid_users.find_one({"telegram_id": 5001})
        self.assertEqual(len(paid_doc["payment_history"]), 1)

    # 2. BingX Internal Transfer Workaround
    async def test_bingx_internal_transfer_flow_and_replay_block(self) -> None:
        pay_info = await get_service_payment_info(self.context, "academy")
        text, markup = render_crypto_payment_screen(pay_info)
        cbs = [btn.callback_data for row in markup.inline_keyboard for btn in row if btn.callback_data]
        self.assertIn("pay:bingx_internal", cbs)

        self.context.user_data["registration"] = {
            "service": "academy",
            "full_name": "BingX Student",
            "duration_key": "lifetime",
            "payment_info": pay_info,
        }

        # User clicks BingX internal button
        q_update = MagicMock()
        q_update.callback_query.data = "pay:bingx_internal"
        q_update.callback_query.answer = AsyncMock()
        q_update.callback_query.edit_message_text = AsyncMock()
        state = await receive_payment_button(q_update, self.context)
        self.assertEqual(state, AWAIT_BINGX_INTERNAL_PROOF)

        # User submits BingX internal transfer ID + screenshot
        m_update = MagicMock()
        m_update.effective_user.id = 4001
        m_update.effective_user.username = "bingx_trader"
        m_update.effective_user.full_name = "BingX Student"
        m_update.effective_message.text = None
        m_update.effective_message.caption = "BINGX-INT-88990011"
        m_update.effective_message.photo = [MagicMock(file_id="PHOTO_FILE_123")]
        m_update.effective_message.document = None
        m_update.effective_message.reply_text = AsyncMock()

        end_state = await receive_bingx_internal_proof(m_update, self.context)
        self.assertEqual(end_state, ConversationHandler.END)

        saved = await self.db.submissions.find_one({"bingx_transfer_id": "BINGX-INT-88990011"})
        self.assertIsNotNone(saved)
        self.assertEqual(saved["payment_method"], "bingx_internal_proof")
        self.assertEqual(saved["receipt_file_id"], "PHOTO_FILE_123")
        card = admin_submission_text(saved)
        self.assertIn("PAWNS BINGX INTERNAL TRANSFER VERIFICATION REQUIRED", card)
        self.assertIn("BINGX-INT-88990011", card)

        # Replay with same BingX Transfer ID is blocked
        self.context.user_data["registration"] = {"service": "academy", "payment_info": pay_info}
        replay_state = await receive_bingx_internal_proof(m_update, self.context)
        self.assertEqual(replay_state, AWAIT_BINGX_INTERNAL_PROOF)

    # 3. Unified Admin-Confirmed Affiliate (Signals Only) + /profile
    async def test_affiliate_submission_admin_approval_and_profile(self) -> None:
        uid = 7001
        await self.db.users.insert_one({"telegram_id": uid, "username": "affuser", "full_name": "Aff User"})
        self.context.user_data["affiliate_flow"] = {"partner_key": "crypto", "referral_link": "https://bingx.com/invite/ATQ29X/"}

        msg_upd = MagicMock()
        msg_upd.effective_user.id = uid
        msg_upd.effective_user.username = "affuser"
        msg_upd.effective_user.full_name = "Aff User"
        msg_upd.effective_message.text = "UID-44556677"
        msg_upd.effective_message.caption = None
        msg_upd.effective_message.photo = []
        msg_upd.effective_message.document = None
        msg_upd.effective_message.reply_text = AsyncMock()

        st = await receive_affiliate_proof(msg_upd, self.context)
        self.assertEqual(st, ConversationHandler.END)
        self.assertEqual(await get_user_affiliate_status(self.db, uid, "crypto"), "pending")

        aff_rec = await self.db.affiliate_submissions.find_one({"telegram_id": uid, "partner_key": "crypto"})
        self.assertIsNotNone(aff_rec)

        # Admin approves affiliate
        adm_upd = MagicMock()
        adm_upd.effective_user.id = 123456789
        adm_upd.effective_user.full_name = "Chief Admin"
        adm_upd.callback_query.data = f"admin:aff_approve:{aff_rec['reference']}"
        adm_upd.callback_query.answer = AsyncMock()
        adm_upd.callback_query.message = MagicMock(photo=None, document=None, edit_text=AsyncMock())
        await admin_affiliate_review(adm_upd, self.context)

        self.assertEqual(await get_user_affiliate_status(self.db, uid, "crypto"), "verified")

        # Check /profile displays member_id and verified Signals affiliate without Affiliate Status button
        prof_upd = MagicMock()
        prof_upd.effective_user.id = uid
        prof_upd.effective_user.username = "affuser"
        prof_upd.effective_user.full_name = "Aff User"
        prof_upd.callback_query = None
        prof_upd.effective_message.reply_text = AsyncMock()
        await show_profile(prof_upd, self.context)
        prof_kwargs = prof_upd.effective_message.reply_text.call_args.kwargs
        prof_text = prof_kwargs.get("text") or prof_upd.effective_message.reply_text.call_args[0][0]
        prof_kb = prof_kwargs.get("reply_markup")
        prof_labels = [btn.text for row in prof_kb.inline_keyboard for btn in row]
        self.assertIn("PWN-MEM-", prof_text)
        self.assertIn("Crypto:</b> ✅ Verified", prof_text)
        self.assertFalse(any("Affiliate" in lbl for lbl in prof_labels))

        # Verify Forex affiliate screen shows ONLY HFM with the official referral URL
        fx_upd = MagicMock()
        fx_upd.callback_query.data = "aff:start:forex"
        fx_upd.callback_query.answer = AsyncMock()
        fx_upd.callback_query.edit_message_text = AsyncMock()
        await affiliate_start(fx_upd, self.context)
        fx_kb = fx_upd.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
        url_buttons = [btn for row in fx_kb.inline_keyboard for btn in row if btn.url]
        self.assertEqual(len(url_buttons), 1)
        self.assertIn("HFM", url_buttons[0].text)
        self.assertEqual(url_buttons[0].url, "https://www.hfm.com/sv/en/?refid=30611980")

    # 4. PAWNS Academy ($30, Direct Payment Crypto+Naira, No Affiliate Gate, No Books Mention)
    async def test_academy_onboarding_direct_payment_and_student_id(self) -> None:
        # Academy intro screen has no book mention and no affiliate requirement
        intro_upd = MagicMock()
        intro_upd.effective_user.id = 8001
        intro_upd.effective_user.username = "newstudent"
        intro_upd.effective_user.full_name = "New Student"
        intro_upd.callback_query = None
        intro_upd.effective_message.reply_text = AsyncMock()
        await show_academy(intro_upd, self.context)
        intro_text = intro_upd.effective_message.reply_text.call_args.kwargs.get("text") or intro_upd.effective_message.reply_text.call_args[0][0]
        intro_kb = intro_upd.effective_message.reply_text.call_args.kwargs.get("reply_markup")
        intro_labels = [btn.text for row in intro_kb.inline_keyboard for btn in row]
        self.assertNotIn("book", intro_text.lower())
        self.assertNotIn("affiliate", intro_text.lower())
        self.assertTrue(any("Enroll in PAWNS Academy" in lbl for lbl in intro_labels))

        # Clicking academy:enroll goes directly to Crypto + Naira payment method selection
        enroll_upd = MagicMock()
        enroll_upd.effective_user.id = 8001
        enroll_upd.effective_user.full_name = "New Student"
        enroll_upd.callback_query.data = "academy:enroll"
        enroll_upd.callback_query.answer = AsyncMock()
        enroll_upd.callback_query.edit_message_text = AsyncMock()
        pay_state = await academy_enroll_start(enroll_upd, self.context)
        self.assertEqual(pay_state, SELECT_PAYMENT_METHOD)
        pay_kb = enroll_upd.callback_query.edit_message_text.call_args.kwargs.get("reply_markup")
        pay_cbs = [btn.callback_data for row in pay_kb.inline_keyboard for btn in row if btn.callback_data]
        self.assertIn("paymethod:crypto", pay_cbs)
        self.assertIn("paymethod:naira", pay_cbs)

        # Configure managed Academy room
        await self.db.set_setting("room_chat_id_academy", "-100111222333", admin_id=123456789)

        student_uid = 8001
        ref = "BM-20261216-ACAD0001"
        await self.db.submissions.insert_one(
            {
                "reference": ref,
                "telegram_id": student_uid,
                "telegram_username": "newstudent",
                "full_name": "New Student",
                "service": "academy",
                "service_name": "PAWNS Academy",
                "amount": "30",
                "currency": "USD / USDT",
                "payment_status": "PENDING",
                "created_at": utc_now(),
            }
        )

        # Admin clicks Verify -> auto-activates Academy & issues Student ID (no book mention)
        verify_upd = MagicMock()
        verify_upd.effective_user.id = 123456789
        verify_upd.effective_user.full_name = "Admin One"
        verify_upd.callback_query.data = f"admin:verify:{ref}"
        verify_upd.callback_query.answer = AsyncMock()
        verify_upd.callback_query.message = MagicMock(photo=None, document=None, edit_text=AsyncMock())

        state = await admin_review_verify_entry(verify_upd, self.context)
        self.assertEqual(state, ConversationHandler.END)

        enr = await self.db.academy_enrollments.find_one({"telegram_id": student_uid})
        self.assertIsNotNone(enr)
        self.assertTrue(enr["student_id"].startswith("PWN-ACA-"))
        self.assertEqual(enr["status"], "active")

        user_doc = await self.db.users.find_one({"telegram_id": student_uid})
        self.assertEqual(user_doc["student_id"], enr["student_id"])
        self.assertTrue(await user_has_active_room_access(self.db, student_uid, "academy"))

    # 5. PAWNS Signals ($10/$15/$20), Upgrades (Difference Pricing), Join Requests & Auto-Kick
    async def test_signals_pricing_upgrade_join_request_and_auto_revoke(self) -> None:
        # Verify pricing
        c_info = await get_service_payment_info(self.context, "signals_crypto")
        f_info = await get_service_payment_info(self.context, "signals_forex")
        all_info = await get_service_payment_info(self.context, "signals_complete")
        self.assertEqual(c_info["amount"], "10")
        self.assertEqual(f_info["amount"], "15")
        self.assertEqual(all_info["amount"], "20")

        # Upgrade differences
        self.assertEqual(await compute_upgrade_difference(self.context, "signals_crypto"), Decimal("10"))
        self.assertEqual(await compute_upgrade_difference(self.context, "signals_forex"), Decimal("5"))

        # Configure Crypto & Forex rooms
        await self.db.set_setting("room_chat_id_crypto", "-1009990001", admin_id=123456789)
        await self.db.set_setting("room_chat_id_forex", "-1009990002", admin_id=123456789)

        trader_uid = 9001
        # Activate Crypto Signals (expires in 20 days)
        orig_exp = utc_now() + timedelta(days=20)
        await self.db.subscriptions.insert_one(
            {
                "reference": "BM-20261216-CRYP0001",
                "telegram_id": trader_uid,
                "service": "signals_crypto",
                "service_name": "PAWNS Crypto Signals",
                "rooms": ["crypto"],
                "status": "active",
                "expires_at": orig_exp,
            }
        )

        # Upgrade to Complete (preserves orig_exp & marks old crypto sub upgraded)
        upg_sub = await activate_signal_subscription(
            db=self.db,
            submission={
                "reference": "BM-20261216-UPGR0001",
                "telegram_id": trader_uid,
                "service": "signals_complete",
                "service_name": "PAWNS Complete Signals Package (Crypto + Forex)",
                "is_upgrade": True,
                "upgrade_from_reference": "BM-20261216-CRYP0001",
                "preserve_expires_at": orig_exp,
            },
            duration_days=30,
        )
        self.assertEqual(upg_sub["expires_at"], orig_exp)
        old_doc = await self.db.subscriptions.find_one({"reference": "BM-20261216-CRYP0001"})
        self.assertEqual(old_doc["status"], "upgraded")
        self.assertTrue(await user_has_active_room_access(self.db, trader_uid, "crypto"))
        self.assertTrue(await user_has_active_room_access(self.db, trader_uid, "forex"))

        # ChatJoinRequestHandler approves active member & declines non-member
        req_ok = MagicMock()
        req_ok.chat_join_request.chat.id = -1009990002
        req_ok.chat_join_request.from_user.id = trader_uid
        await handle_chat_join_request(req_ok, self.context)
        self.context.bot.approve_chat_join_request.assert_called_with(chat_id=-1009990002, user_id=trader_uid)

        req_no = MagicMock()
        req_no.chat_join_request.chat.id = -1009990002
        req_no.chat_join_request.from_user.id = 99999
        await handle_chat_join_request(req_no, self.context)
        self.context.bot.decline_chat_join_request.assert_called_with(chat_id=-1009990002, user_id=99999)

        # Expired subscriber is auto-revoked via ban + unban
        expired_uid = 9002
        await self.db.subscriptions.insert_one(
            {
                "reference": "BM-20261216-EXPR0001",
                "telegram_id": expired_uid,
                "service": "signals_forex",
                "service_name": "PAWNS Forex Signals",
                "rooms": ["forex"],
                "status": "active",
                "expires_at": utc_now() - timedelta(hours=2),
            }
        )
        _, expired_cnt = await run_subscription_expiry_check(self.context.application)
        self.assertEqual(expired_cnt, 1)
        self.context.bot.ban_chat_member.assert_called_with(chat_id=-1009990002, user_id=expired_uid)
        self.context.bot.unban_chat_member.assert_called_with(
            chat_id=-1009990002, user_id=expired_uid, only_if_banned=True
        )

    # 6. PAWNS Investment (Disabled Gate, /toggleinvestment, Green Legal Consent, KYC & /investorreport)
    async def test_investment_toggle_legal_consent_kyc_and_investorreport(self) -> None:
        # Disabled by default
        self.assertFalse(await is_investment_enabled(self.context))

        apply_upd = MagicMock()
        apply_upd.callback_query.answer = AsyncMock()
        apply_upd.callback_query.edit_message_text = AsyncMock()
        blocked_state = await inv_apply_start(apply_upd, self.context)
        self.assertEqual(blocked_state, ConversationHandler.END)
        self.assertIn("Disabled", apply_upd.callback_query.edit_message_text.call_args[0][0])

        # Admin enables via toggle callback
        tog_upd = MagicMock()
        tog_upd.effective_user.id = 123456789
        tog_upd.effective_user.full_name = "Admin One"
        tog_upd.callback_query.data = "admin:inv_toggle:on"
        tog_upd.callback_query.answer = AsyncMock()
        tog_upd.callback_query.edit_message_text = AsyncMock()
        await admin_toggle_investment_callback(tog_upd, self.context)
        self.assertTrue(await is_investment_enabled(self.context))

        # Now apply_start displays Agreement with green style="success" Accept button
        apply_upd.callback_query.edit_message_text.reset_mock()
        agr_state = await inv_apply_start(apply_upd, self.context)
        self.assertEqual(agr_state, INV_AGREEMENT)
        kb = apply_upd.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
        accept_btn = kb.inline_keyboard[0][0]
        self.assertEqual(accept_btn.style, "success")
        self.assertEqual(accept_btn.callback_data, "inv_consent:accept")

        # User accepts legal agreement -> recorded in db.legal_consents
        inv_uid = 6001
        cons_upd = MagicMock()
        cons_upd.effective_user.id = inv_uid
        cons_upd.effective_user.username = "investor_jane"
        cons_upd.effective_user.full_name = "Jane Investor"
        cons_upd.callback_query.id = "cbq_legal_1"
        cons_upd.callback_query.data = "inv_consent:accept"
        cons_upd.callback_query.message.chat_id = inv_uid
        cons_upd.callback_query.message.message_id = 55
        cons_upd.callback_query.answer = AsyncMock()
        cons_upd.callback_query.edit_message_text = AsyncMock()

        next_state = await inv_receive_consent(cons_upd, self.context)
        self.assertEqual(next_state, INV_APP_FULL_NAME)
        consent_doc = await self.db.legal_consents.find_one({"telegram_id": inv_uid})
        self.assertIsNotNone(consent_doc)
        self.assertTrue(consent_doc["accepted"])
        self.assertEqual(len(consent_doc["document_text_hash"]), 64)

        # Submit KYC -> encrypted at rest
        self.context.user_data["inv_application"]["full_name"] = "Jane Investor"
        self.context.user_data["inv_application"]["investment_amount"] = "250"
        kyc_upd = MagicMock()
        kyc_upd.effective_user.id = inv_uid
        kyc_upd.effective_message.text = "Nigeria | jane@example.com | +2348011112222 | NIN 9988776655"
        kyc_upd.effective_message.reply_text = AsyncMock()
        await inv_receive_kyc_and_proceed_to_payment(kyc_upd, self.context)

        u_doc = await self.db.users.find_one({"telegram_id": inv_uid})
        self.assertTrue(u_doc["encrypted_kyc"].startswith("v1:"))
        self.assertNotIn("9988776655", u_doc["encrypted_kyc"])

        # Activate investor -> issues PWN-INV-00001 + 90-day maturity
        inv_doc = await activate_investor_record(
            db=self.db,
            submission={
                "reference": "BM-20261216-INV00001",
                "telegram_id": inv_uid,
                "telegram_username": "investor_jane",
                "full_name": "Jane Investor",
                "amount": "250",
                "consent_reference": consent_doc["reference"],
            },
            verified_by=123456789,
        )
        self.assertEqual(inv_doc["investor_id"], "PWN-INV-00001")
        self.assertEqual((inv_doc["maturity_date"] - inv_doc["commencement_date"]).days, 90)

        # Admin /investorreport flow (validate ID -> type -> body -> preview -> confirm)
        rep_start = MagicMock()
        rep_start.effective_user.id = 123456789
        rep_start.callback_query = None
        rep_start.effective_message.reply_text = AsyncMock()
        self.assertEqual(await admin_investor_report_start(rep_start, self.context), INV_REPORT_ID_INPUT)

        rep_id = MagicMock()
        rep_id.effective_message.text = "PWN-INV-00001"
        rep_id.effective_message.reply_text = AsyncMock()
        self.assertEqual(await receive_investor_report_id(rep_id, self.context), INV_REPORT_TYPE_SELECT)
        self.assertIn("🟢 ACTIVE", rep_id.effective_message.reply_text.call_args[0][0])

        rep_type = MagicMock()
        rep_type.callback_query.data = "invrep:type:maturity"
        rep_type.callback_query.answer = AsyncMock()
        rep_type.callback_query.edit_message_text = AsyncMock()
        self.assertEqual(await receive_investor_report_type(rep_type, self.context), INV_REPORT_BODY_INPUT)

        rep_body = MagicMock()
        rep_body.effective_message.text = "Final 3-month performance summary: +112% net. Settlement ready."
        rep_body.effective_message.reply_text = AsyncMock()
        self.assertEqual(await receive_investor_report_body(rep_body, self.context), INV_REPORT_CONFIRM)
        self.assertIn("INVESTOR REPORT PREVIEW", rep_body.effective_message.reply_text.call_args[0][0])

        rep_confirm = MagicMock()
        rep_confirm.effective_user.id = 123456789
        rep_confirm.callback_query.data = "invrep:confirm"
        rep_confirm.callback_query.answer = AsyncMock()
        rep_confirm.callback_query.edit_message_text = AsyncMock()
        self.assertEqual(await confirm_investor_report_send(rep_confirm, self.context), ConversationHandler.END)

        # Report saved & investor transitioned to matured
        saved_rep = await self.db.investor_reports.find_one({"investor_id": "PWN-INV-00001"})
        self.assertIsNotNone(saved_rep)
        self.assertTrue(saved_rep["delivered"])
        updated_inv = await self.db.investments.find_one({"investor_id": "PWN-INV-00001"})
        self.assertEqual(updated_inv["status"], "matured")

    # 7. Admin Dashboard Metrics, CSV Exports, /override & Main Menu Structure
    async def test_admin_dashboard_csv_exports_override_and_menu(self) -> None:
        # Main menu removes Synthetic & Affiliate Status, keeps Referral Program
        kb = main_menu_keyboard(is_admin_user=True)
        labels = [btn.text for row in kb.inline_keyboard for btn in row]
        self.assertTrue(any("Academy" in l for l in labels))
        self.assertTrue(any("Signals" in l for l in labels))
        self.assertTrue(any("Referral Program" in l for l in labels))
        self.assertTrue(any("My Profile" in l for l in labels))
        self.assertFalse(any("Synthetic" in l for l in labels))
        self.assertFalse(any("Affiliate" in l for l in labels))

        # Manual Admin Override: Academy + Signal + Affiliate (Signals partner)
        ovr_upd = MagicMock()
        ovr_upd.effective_user.id = 123456789
        ovr_upd.effective_message.reply_text = AsyncMock()

        self.context.args = ["academy", "5501", "Scholarship grant"]
        await admin_override_cmd(ovr_upd, self.context)
        self.assertIsNotNone(await self.db.academy_enrollments.find_one({"telegram_id": 5501}))

        self.context.args = ["signal", "5502", "complete", "30", "VIP partner comp"]
        await admin_override_cmd(ovr_upd, self.context)
        self.assertIsNotNone(await self.db.subscriptions.find_one({"telegram_id": 5502, "service": "signals_complete"}))

        self.context.args = ["affiliate", "5501", "crypto", "waived", "Direct partner onboarding"]
        await admin_override_cmd(ovr_upd, self.context)
        self.assertEqual(await get_user_affiliate_status(self.db, 5501, "crypto"), "waived")

        # Dashboard metrics reflect all seeded records
        metrics = await collect_dashboard_metrics(self.db, self.context)
        self.assertGreaterEqual(metrics["total_academy"], 1)
        self.assertGreaterEqual(metrics["active_complete"], 1)

        # CSV export works for all 6 datasets
        for dataset in ("members", "academy", "subscriptions", "payments", "affiliates", "investments"):
            fname, raw_bytes = await generate_csv_bytes(self.db, dataset)
            self.assertTrue(fname.endswith(".csv"))
            self.assertGreater(len(raw_bytes), 10)


if __name__ == "__main__":
    unittest.main()

