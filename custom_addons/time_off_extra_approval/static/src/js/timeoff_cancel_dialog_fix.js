import { patch } from "@web/core/utils/patch";
import { DateTimeField } from "@web/views/fields/datetime/datetime_field";
import { TimeOffDialogFormController } from "@hr_holidays/views/view_dialog/form_view_dialog";

patch(DateTimeField.prototype, {
    getFormattedValue(valueIndex, numeric = this.props.numeric) {
        if (
            this.props.record?.resModel === "hr.leave" &&
            this.props.name === "request_date_from"
        ) {
            const value = this.values[valueIndex];
            if (value && typeof value.toFormat === "function") {
                return value.toFormat("dd/MM/yyyy");
            }
        }
        return super.getFormattedValue(valueIndex, numeric);
    },
});

patch(TimeOffDialogFormController.prototype, {
    get canCancel() {
        return !this.record.isNew && super.canCancel;
    },

    cancelRecord() {
        const leaveId = this.record.resId;
        if (!leaveId || this.record.isNew) {
            this.deleteRecord();
            this.props.onCancelLeave();
            return;
        }
        this.leaveCancelWizard(leaveId, () => {
            this.props.onLeaveCancelled();
        });
        this.props.onCancelLeave();
    },
});
