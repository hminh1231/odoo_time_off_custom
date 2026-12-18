# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import models

_logger = logging.getLogger(__name__)


class DiscussChannel(models.Model):
    _inherit = "discuss.channel"

    def message_post(self, **kwargs):
        message = super().message_post(**kwargs)
        # Silent posts are interactive bot replies and the OdooBot onboarding
        # greeting: the user is already in Odoo, so do not push them to Zalo.
        if kwargs.get("silent") or self.env.context.get("business_bot_no_zalo"):
            return message
        try:
            Zalo = self.env["business.bot.zalo"]
            Zalo._queue_after_commit(
                Zalo._payloads_for_message(self, message, kwargs.get("body"))
            )
        except Exception:
            _logger.exception(
                "business_discuss_bots: failed to queue Zalo forward channel_id=%s", self.id
            )
        return message
