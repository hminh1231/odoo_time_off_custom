# -*- coding: utf-8 -*-
"""Quy tắc nghiệp vụ đơn nghỉ phép LUG (chuyển từ module giao diện time_off_custom_ui):

- Lý do nghỉ: ai đọc được đơn đều thấy lý do (quyền sửa giữ nguyên).
- Chỉ người tạo đơn / nhân viên của đơn được sửa nội dung, xóa đơn (quản trị hệ thống không bị chặn).
- Quản trị hệ thống xóa hẳn đơn.
- Ô "Không cần bàn giao" không tự tích theo chức danh.
- Email: chỉ gửi cho người tạo đơn khi đơn được duyệt xong / bị từ chối; thông báo khác vào hộp thư Odoo.
- Danh sách Tất cả đơn nghỉ phép: NT / CHT chỉ thấy đơn NT, CHT, NV cửa hàng; ẩn đơn đã trả lời bàn giao.
- NT / CHT xin nghỉ: chuyển cấp (bàn giao / duyệt) dừng ở ASM.
"""
from markupsafe import Markup

from odoo import _, api, models
from odoo.exceptions import UserError


class HrLeave(models.Model):
    _inherit = "hr.leave"

    # Lý do xin nghỉ phép: ai đọc được đơn (theo phân quyền hiện có) cũng thấy lý do, kể cả người nhận bàn giao
    # (Odoo gốc chỉ cho người làm đơn / quản lý trực tiếp / cán bộ nhân sự, người khác thấy "*****").
    # Chỉ đổi phần XEM; quyền SỬA lý do (_inverse_description) giữ nguyên.
    def _compute_description(self):
        self.check_access("read")
        for leave in self:
            leave.name = leave.sudo().private_name

    def _compute_leave_reason_display(self):
        for leave in self:
            leave.leave_reason_display = (leave.sudo().private_name or "").strip()

    # ---- Chỉ người tạo đơn (hoặc chính nhân viên của đơn) được sửa nội dung / xóa đơn ----
    # Người duyệt, người nhận bàn giao, quản lý... chỉ xem + bấm nút duyệt / bàn giao.
    # Quản trị hệ thống (base.group_system) và các xử lý nội bộ chạy sudo không bị chặn.
    _LUG_CONTENT_FIELDS = frozenset({
        "name", "private_name", "holiday_status_id", "employee_id", "employee_ids",
        "request_date_from", "request_date_to", "request_hour_from", "request_hour_to",
        "request_unit_half", "request_unit_hours", "request_date_from_period",
        "request_date_to_period", "supported_attachment_ids", "handover_acceptance_ids",
    })

    def _lug_is_content_owner(self):
        self.ensure_one()
        if not self.id:
            return True
        uid = self.env.uid
        rec = self.sudo()
        return rec.create_uid.id == uid or rec.employee_id.user_id.id == uid

    def _lug_content_locked(self):
        """Các đơn mà user hiện tại KHÔNG được sửa nội dung / xóa."""
        if self.env.su or self.env.user.has_group("base.group_system"):
            return self.browse()
        return self.filtered(lambda l: not l._lug_is_content_owner())

    def lug_can_edit_content(self):
        """Gọi từ khung Ngày nghỉ: False -> mở popup chỉ đọc."""
        return not self.exists()._lug_content_locked()

    def write(self, vals):
        if self._LUG_CONTENT_FIELDS.intersection(vals) and self._lug_content_locked():
            raise UserError(_("Bạn không có quyền thay đổi nội dung đơn nghỉ phép của người khác."))
        return super().write(vals)

    def unlink(self):
        if self._lug_content_locked():
            raise UserError(_("Bạn không có quyền xóa đơn nghỉ phép của người khác."))
        return super().unlink()

    def _lug_check_admin(self):
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Chỉ quản trị hệ thống mới được sửa / xóa đơn nghỉ phép."))

    def action_lug_admin_delete(self):
        """Xóa hẳn đơn (không lưu lại), kể cả đơn đang trong quá trình duyệt / đã duyệt."""
        self._lug_check_admin()
        leaves = self.sudo().with_context(leave_skip_state_check=True, leave_skip_date_check=True)
        leaves.filtered(lambda l: l.state in ("validate", "validate1"))._remove_resource_leave()
        leaves.unlink()
        return False  # danh sách tự nạp lại sau khi bấm nút

    # Ô "Không cần bàn giao" mặc định chưa tích: bỏ phần tự tích theo chức danh
    # (lúc chọn nhân viên và lúc lưu). Quyền miễn bàn giao vẫn giữ nguyên vì khi nộp
    # đơn time_off_work_handover kiểm tra _should_skip_work_handover() theo chức danh.
    @api.onchange("employee_id")
    def _onchange_employee_id_apply_handover_exemption(self):
        for leave in self:
            if leave.skip_work_handover and not leave._can_skip_work_handover_by_job_title(
                leave._get_effective_employee_for_skip_handover()
            ):
                leave.skip_work_handover = False

    def _apply_job_title_work_handover_exemption(self):
        return self

    # ---- Email: CHỈ gửi email cho người tạo đơn khi đơn được duyệt xong / bị từ chối ----
    # Mọi thông báo khác của đơn nghỉ phép (đến lượt duyệt, phân công hoạt động, đổi trạng thái...)
    # không gửi email nữa: user nội bộ vẫn nhận trong hộp thư Odoo (chuông / Thảo luận).
    def _lug_mail_allowed_partner(self, message, msg_vals):
        if len(self) != 1 or self.state not in ("validate", "refuse"):
            return False
        requester = self.sudo().employee_id.user_id.partner_id
        if not requester:
            return False
        vals = msg_vals or {}
        subtype_id = vals.get("subtype_id") or (message.subtype_id.id if message else False)
        if subtype_id != self.env["ir.model.data"]._xmlid_to_res_id("mail.mt_note"):
            return False
        pids = vals.get("partner_ids")
        if pids is None:
            pids = message.partner_ids.ids if message else []
        pids = [p[1] if isinstance(p, (list, tuple)) else p for p in (pids or [])]
        return requester.id if requester.id in pids else False

    def action_refuse(self, reason=False):
        """Sau khi từ chối: gửi 1 thông báo (kèm email) cho người tạo đơn."""
        before = {leave.id: leave.state for leave in self}
        res = super().action_refuse(reason=reason)
        for leave in self:
            if before.get(leave.id) == "refuse" or leave.state != "refuse":
                continue
            partner = leave.sudo().employee_id.user_id.partner_id
            if not partner:
                continue
            body = Markup("Đơn <b>%s</b> của bạn (%s) đã bị <b>từ chối</b> bởi %s.") % (
                leave.holiday_status_id.display_name or "",
                leave._lug_rule_period_text(),
                self.env.user.display_name,
            )
            reason_text = (reason or "").strip()
            if reason_text:
                body += Markup("<br/>Lý do: %s") % reason_text
            leave.sudo().message_post(body=body, partner_ids=partner.ids, subtype_xmlid="mail.mt_note")
        return res

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        recipients = super()._notify_get_recipients(message, msg_vals=msg_vals, **kwargs)
        allowed = self._lug_mail_allowed_partner(message, msg_vals)
        out = []
        for rdata in recipients:
            if rdata.get("notif") == "email" and rdata.get("id") != allowed:
                if rdata.get("uid") and not rdata.get("share"):
                    rdata["notif"] = "inbox"
                else:
                    continue
            out.append(rdata)
        return out

    # Tất cả đơn nghỉ phép: user Nhóm trưởng / Cửa hàng trưởng chỉ thấy đơn của NT, CHT, Nhân viên CH
    _LUG_STORE_VIEWER_ROLES = ("NT", "CHT")
    _LUG_STORE_VISIBLE_ROLES = ("NT", "CHT", "NVBH")

    @api.model
    def lug_store_scope_domain(self):
        """Domain thêm cho danh sách Tất cả đơn nghỉ phép ([] = không giới hạn):
        - NT / CHT chỉ thấy đơn của NT, CHT, Nhân viên CH;
        - người nhận bàn giao đã trả lời bàn giao (chấp nhận / từ chối) thì đơn đó ẩn khỏi danh sách,
          trừ khi user còn là người duyệt / quản lý của đơn.
        """
        if self.env.su:
            return []
        user = self.env.user
        if user.has_group("base.group_system") or user.has_group("hr_holidays.group_hr_holidays_manager"):
            return []
        domain = []
        Emp = self.env["hr.employee"].sudo().with_context(active_test=False)
        me = user.sudo().employee_id
        if "checklist_role_code" in Emp._fields and me and me.checklist_role_code in self._LUG_STORE_VIEWER_ROLES:
            ids = Emp.search([("checklist_role_code", "in", list(self._LUG_STORE_VISIBLE_ROLES))]).ids
            domain.append(("employee_id", "in", ids))
        if not user.has_group("hr_holidays.group_hr_holidays_user"):
            hide = self._lug_handover_done_ids()
            if hide:
                domain.append(("id", "not in", hide))
        return domain

    # NT / CHT xin nghỉ: chuyển cấp (bàn giao không ai nhận / quá hạn duyệt) dừng ở ASM trên sơ đồ tổ chức
    _LUG_ESCALATION_CAP_TITLE = "asm"

    def _lug_store_escalation_cap_title(self):
        """Chức danh ASM đầu tiên phía trên người xin nghỉ (chỉ khi người xin nghỉ là NT / CHT), không có thì False."""
        self.ensure_one()
        emp = self.employee_id.sudo()
        if not emp or "checklist_role_code" not in emp._fields:
            return False
        if emp.checklist_role_code not in self._LUG_STORE_VIEWER_ROLES:
            return False
        cur, seen = emp, set()
        while cur.parent_id and cur.parent_id.id not in seen:
            seen.add(cur.id)
            cur = cur.parent_id.sudo()
            title = (cur.job_title or "").strip()
            if title.casefold() == self._LUG_ESCALATION_CAP_TITLE and cur.user_id and not cur.user_id.share:
                return title
        return False

    def _handover_max_escalation_job_title(self):
        return self._lug_store_escalation_cap_title() or super()._handover_max_escalation_job_title()

    def _approval_max_escalation_job_title(self):
        return self._lug_store_escalation_cap_title() or super()._approval_max_escalation_job_title()

    def _lug_owner_at_or_above_store_cap(self, owner):
        """NT / CHT: người đang giữ chuyển cấp là ASM hoặc đã ở trên ASM (đơn cũ) → không chuyển tiếp nữa."""
        self.ensure_one()
        if not owner or not self._lug_store_escalation_cap_title():
            return False
        cap_user = self._get_handover_escalation_cap_user_for_max_title()
        if not cap_user:
            return False
        return owner == cap_user or self._user_is_ancestor_manager(owner, cap_user)

    def _approval_is_max_escalation_reached(self):
        if self._lug_owner_at_or_above_store_cap(self.approval_escalation_user_id):
            return True
        return super()._approval_is_max_escalation_reached()

    def _handover_is_max_escalation_reached(self):
        if self._lug_owner_at_or_above_store_cap(self.handover_escalation_user_id):
            return True
        return super()._handover_is_max_escalation_reached()

    @api.model
    def _lug_handover_done_ids(self):
        """Đơn mà user chỉ là người nhận bàn giao và đã trả lời bàn giao xong."""
        uid = self.env.uid
        leaves = self.sudo().with_context(active_test=False).search([
            ("employee_id.user_id", "!=", uid),
            ("handover_acceptance_ids", "any", [("employee_id.user_id", "=", uid), ("state", "in", ("accepted", "refused"))]),
        ])
        out = []
        for leave in leaves:
            if leave.handover_acceptance_ids.filtered(lambda a: a.employee_id.user_id.id == uid and a.state == "pending"):
                continue
            involved = (
                uid in leave.approval_actionable_user_ids.ids
                or uid in leave.responsible_approval_line_ids.mapped("user_id").ids
                or uid in leave.multi_approval_line_ids.mapped("approver_user_id").ids
                or leave.employee_id.leave_manager_id.id == uid
                or leave.employee_id.parent_id.user_id.id == uid
            )
            if not involved:
                out.append(leave.id)
        return out

    def _lug_rule_period_text(self):
        """Khoảng ngày nghỉ "dd/mm/yyyy" hoặc "dd/mm - dd/mm/yyyy" (dùng trong thông báo từ chối)."""
        self.ensure_one()
        d_from = self.request_date_from
        d_to = self.request_date_to or d_from
        if not d_from:
            return ""
        if d_from == d_to:
            return d_from.strftime("%d/%m/%Y")
        if d_from.year == d_to.year:
            return "%s - %s" % (d_from.strftime("%d/%m"), d_to.strftime("%d/%m/%Y"))
        return "%s - %s" % (d_from.strftime("%d/%m/%Y"), d_to.strftime("%d/%m/%Y"))
