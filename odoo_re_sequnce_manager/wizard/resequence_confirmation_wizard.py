from odoo import fields, models, _
from odoo.exceptions import UserError


class ResequenceConfirmationWizard(models.TransientModel):
    _name = "odoo.resequence.confirmation.wizard"
    _description = "Confirm Re-sequencing"

    manager_id = fields.Many2one(
        "odoo.resequence.manager",
        required=True,
        readonly=True,
        ondelete="cascade",
    )
    record_count = fields.Integer(string="Records to Re-sequence", readonly=True)

    def action_confirm(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only Settings administrators can re-sequence records."))
        return self.manager_id._run_resequence()
