# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Forward Discuss bot DMs to the Zalo relay server.

Same contract as the KHAN ``daily.task.zalo`` sender:
POST {url} with JSON {"phone": "0xxxxxxxxx", "message": "..."}.

System parameters (Settings > Technical > System Parameters):
- business_discuss_bots.zalo_enabled : True/False (default True)
- business_discuss_bots.zalo_url     : default http://127.0.0.1:8000/send

Messages are sent after the transaction commits, so a rolled-back workflow
never reaches Zalo. A failed send is only logged and never breaks the workflow.
"""
import html
import logging
import re

from odoo import api, models

_logger = logging.getLogger(__name__)

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

DEFAULT_URL = "http://127.0.0.1:8000/send"
TIMEOUT = 5.0

_STATUS_BLOCK_RE = re.compile(
    r'<div[^>]*class="[^"]*o_timeoff_discuss_notify_status[^"]*"[^>]*>.*?</div>',
    re.IGNORECASE | re.DOTALL,
)
_LINK_RE = re.compile(
    r"<a\b[^>]*?href=(['\"])(.*?)\1[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL
)
_BREAK_RE = re.compile(r"<br\s*/?>|</(?:p|div|li|tr|h[1-6])\s*>", re.IGNORECASE)
_LIST_ITEM_RE = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


class BusinessBotZalo(models.AbstractModel):
    _name = "business.bot.zalo"
    _description = "Send Discuss bot messages to Zalo"

    # ------------------------------------------------------------ settings
    @api.model
    def _zalo_enabled(self):
        val = self.env["ir.config_parameter"].sudo().get_param(
            "business_discuss_bots.zalo_enabled", "True"
        )
        return str(val).strip().lower() not in ("0", "false", "no", "off", "")

    @api.model
    def _zalo_url(self):
        return (
            self.env["ir.config_parameter"].sudo().get_param("business_discuss_bots.zalo_url")
            or DEFAULT_URL
        ).strip()

    # ------------------------------------------------------------ phone
    @api.model
    def _normalize_phone(self, value):
        """'+84 949.662.951' -> '0949662951'. Invalid -> False."""
        digits = re.sub(r"[^\d+]", "", value or "")
        if digits.startswith("+84"):
            digits = "0" + digits[3:]
        elif digits.startswith("84") and len(digits) == 11:
            digits = "0" + digits[2:]
        digits = digits.lstrip("+")
        return digits if re.fullmatch(r"0\d{9,10}", digits) else False

    @api.model
    def _partner_phone(self, partner):
        """Employee mobile -> work phone -> private phone, then the contact's phone."""
        partner = partner.sudo()
        candidates = []
        user = partner.user_ids.filtered(lambda u: not u.share)[:1]
        if user and "hr.employee" in self.env:
            employee = self.env["hr.employee"].sudo().search(
                [("user_id", "=", user.id)], limit=1
            )
            if employee:
                candidates += [
                    employee.mobile_phone,
                    employee.work_phone,
                    getattr(employee, "private_phone", False),
                ]
        candidates += [getattr(partner, "mobile", False), partner.phone]
        for cand in candidates:
            phone = self._normalize_phone(cand)
            if phone:
                return phone
        return False

    # ------------------------------------------------------------ text
    @api.model
    def _html_to_zalo_text(self, body):
        """Discuss HTML -> plain text; links become '🔗 label: absolute URL'."""
        text = str(body or "")
        # "Trạng thái / Đã xem" only makes sense inside Discuss.
        text = _STATUS_BLOCK_RE.sub("", text)
        base_url = (
            self.env["ir.config_parameter"].sudo().get_param("web.base.url") or ""
        ).rstrip("/")

        def _link(match):
            href = html.unescape(match.group(2) or "").strip()
            label = html.unescape(_TAG_RE.sub("", match.group(3) or "")).strip()
            if href.startswith("/"):
                href = base_url + href
            if not href.startswith(("http://", "https://")):
                return label
            return "\n🔗 %s: %s\n" % (label, href) if label else "\n🔗 %s\n" % href

        text = _LINK_RE.sub(_link, text)
        text = _BREAK_RE.sub("\n", text)
        text = _LIST_ITEM_RE.sub("• ", text)
        text = html.unescape(_TAG_RE.sub("", text)).replace("\xa0", " ")
        lines = [line.strip() for line in text.split("\n")]
        text = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    # ------------------------------------------------------------ bots
    @api.model
    def _bot_author_partners(self):
        partners = self.env["res.users"].sudo()._business_discuss_bot_users().partner_id
        odoobot = self.env.ref("base.partner_root", raise_if_not_found=False)
        return partners | odoobot if odoobot else partners

    @api.model
    def _payloads_for_message(self, channel, message, raw_body):
        """Build the Zalo payloads for a bot DM (one per human recipient)."""
        if not message or channel.channel_type != "chat" or not self._zalo_enabled():
            return []
        bots = self._bot_author_partners()
        author = message.author_id
        if not author or author not in bots:
            return []
        text = self._html_to_zalo_text(raw_body if raw_body is not None else message.body)
        if not text:
            return []
        message_text = "%s\n— %s" % (text, author.name)
        payloads = []
        for partner in channel.sudo().channel_member_ids.partner_id - bots:
            phone = self._partner_phone(partner)
            if phone:
                payloads.append({"phone": phone, "message": message_text})
            else:
                _logger.info(
                    "business_discuss_bots: Zalo skipped, no valid phone for partner_id=%s",
                    partner.id,
                )
        return payloads

    # ------------------------------------------------------------ send
    @api.model
    def _post_payload(self, url, payload):
        """HTTP POST one message. True if the server answered 2xx."""
        try:
            if httpx is not None:
                resp = httpx.post(url, json=payload, timeout=TIMEOUT)
                ok, status = resp.is_success, resp.status_code
            else:  # httpx not installed: use requests (shipped with Odoo)
                import requests

                resp = requests.post(url, json=payload, timeout=TIMEOUT)
                ok, status = resp.ok, resp.status_code
            if not ok:
                _logger.warning(
                    "business_discuss_bots: Zalo %s returned %s for %s", url, status, payload["phone"]
                )
            return ok
        except Exception as exc:
            _logger.warning(
                "business_discuss_bots: Zalo send to %s failed (%s)", payload["phone"], exc
            )
            return False

    @api.model
    def send_zalo(self, phone, message):
        """Send one message right away (same signature idea as KHAN's send_zalo)."""
        phone = self._normalize_phone(phone)
        if not phone or not (message or "").strip() or not self._zalo_enabled():
            return False
        return self._post_payload(self._zalo_url(), {"phone": phone, "message": message})

    @api.model
    def _queue_after_commit(self, payloads):
        """Send after COMMIT so rolled-back transactions never notify anyone."""
        if not payloads:
            return
        url = self._zalo_url()
        post = self._post_payload

        def _send():
            for payload in payloads:
                post(url, payload)

        self.env.cr.postcommit.add(_send)
