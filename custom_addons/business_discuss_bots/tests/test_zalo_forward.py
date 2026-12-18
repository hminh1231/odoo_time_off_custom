from unittest.mock import patch

from markupsafe import Markup

from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.business_discuss_bots.models.discuss_bot_zalo import BusinessBotZalo


@tagged("post_install", "-at_install")
class TestZaloForward(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Zalo = cls.env["business.bot.zalo"]
        cls.env["ir.config_parameter"].sudo().set_param("web.base.url", "https://erp.example.com")
        cls.env["ir.config_parameter"].sudo().set_param("business_discuss_bots.zalo_enabled", "True")
        cls.user = new_test_user(cls.env, login="zalo-forward-user", groups="base.group_user")
        cls.user.partner_id.phone = "+84 949.662.951"
        cls.bot_user = cls.env.ref("business_discuss_bots.user_bot_approval")
        cls.chat = (
            cls.env["discuss.channel"]
            .with_user(cls.user)
            .sudo()
            ._get_or_create_chat([cls.bot_user.partner_id.id], pin=True)
        )

    def _post_as_bot(self, body, **kwargs):
        with patch.object(BusinessBotZalo, "_queue_after_commit") as queue:
            self.chat.with_user(self.bot_user).sudo().message_post(
                body=body,
                message_type="comment",
                subtype_xmlid="mail.mt_comment",
                author_id=self.bot_user.partner_id.id,
                **kwargs,
            )
        return queue.call_args[0][0] if queue.called else None

    def test_normalize_phone(self):
        self.assertEqual(self.Zalo._normalize_phone("+84 949.662.951"), "0949662951")
        self.assertEqual(self.Zalo._normalize_phone("84949662951"), "0949662951")
        self.assertFalse(self.Zalo._normalize_phone("12345"))

    def test_html_to_text(self):
        body = Markup(
            "<b>ĐƠN XIN NGHỈ PHÉP</b> (1 phần)<br/>Nhân viên: <b>A &amp; B</b><br/>"
            '<div class="o_timeoff_discuss_notify_status">Trạng thái: <b>Chưa duyệt</b><br/>'
            "<b>Chưa xem</b></div><br/>"
            '<a href="/odoo/hr.leave/7" data-oe-id="7">Xem chi tiết</a>'
        )
        text = self.Zalo._html_to_zalo_text(body)
        self.assertEqual(
            text,
            "ĐƠN XIN NGHỈ PHÉP (1 phần)\nNhân viên: A & B\n\n"
            "🔗 Xem chi tiết: https://erp.example.com/odoo/hr.leave/7",
        )

    def test_bot_dm_is_forwarded(self):
        payloads = self._post_as_bot(Markup("Đơn của bạn đã được <b>phê duyệt</b>."))
        self.assertEqual(
            payloads,
            [
                {
                    "phone": "0949662951",
                    "message": "Đơn của bạn đã được phê duyệt.\n— %s" % self.bot_user.partner_id.name,
                }
            ],
        )

    def test_silent_reply_is_not_forwarded(self):
        self.assertIsNone(self._post_as_bot("Xin chào", silent=True))

    def test_disabled_sends_nothing(self):
        self.env["ir.config_parameter"].sudo().set_param("business_discuss_bots.zalo_enabled", "False")
        self.assertEqual(self._post_as_bot("Xin chào"), [])

    def test_user_message_is_not_forwarded(self):
        with patch.object(BusinessBotZalo, "_queue_after_commit") as queue:
            self.chat.with_user(self.user).message_post(
                body="hello", message_type="comment", subtype_xmlid="mail.mt_comment"
            )
        self.assertEqual(queue.call_args[0][0], [])
