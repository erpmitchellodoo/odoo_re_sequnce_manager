import uuid

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.osv import expression
from odoo.tools.safe_eval import safe_eval


class ResequenceManager(models.Model):
    _name = "odoo.resequence.manager"
    _description = "Re-sequence Manager"
    _order = "name, id"

    name = fields.Char(required=True, default=lambda self: _("Re-sequence Manager"))
    sequence_scope = fields.Selection(
        [("company", "Company-specific"), ("global", "Global")],
        string="Sequence Scope",
        required=True,
        default="company",
    )
    company_id = fields.Many2one(
        "res.company",
        default=lambda self: self.env.company,
        index=True,
    )
    state = fields.Selection(
        [("draft", "Draft"), ("confirm", "Confirm"), ("done", "Done")],
        required=True,
        default="draft",
        copy=False,
        readonly=True,
    )
    model_id = fields.Many2one(
        "ir.model",
        string="Model",
        required=True,
        ondelete="cascade",
        domain="[('transient', '=', False)]",
    )
    model_name = fields.Char(related="model_id.model", string="Technical Model", store=True)
    record_domain = fields.Char(
        string="Record Filter",
        default="[]",
        help="Optional domain used to select which records will be re-sequenced.",
    )
    sequence_field_id = fields.Many2one(
        "ir.model.fields",
        string="Sequence Field",
        required=True,
        ondelete="cascade",
        domain="[('model_id', '=', model_id), ('ttype', '=', 'char'), ('store', '=', True), ('compute', '=', False), ('related', '=', False)]",
        help="Stored text field that contains the document number, for example Name on Sales Order.",
    )
    sequence_id = fields.Many2one(
        "ir.sequence",
        string="Connected Sequence",
        required=True,
        check_company=True,
        domain="[('active', '=', True), ('company_id', '=', company_id)]",
        help="Sequence used to generate the replacement values.",
    )
    order_by = fields.Selection(
        [("id", "Record ID"), ("date", "Date Field")],
        required=True,
        default="id",
    )
    date_field_id = fields.Many2one(
        "ir.model.fields",
        string="Date Field",
        ondelete="cascade",
        domain="[('model_id', '=', model_id), ('ttype', 'in', ('date', 'datetime')), ('store', '=', True)]",
    )
    direction = fields.Selection(
        [("asc", "Oldest / Lowest First"), ("desc", "Newest / Highest First")],
        required=True,
        default="asc",
    )
    start_number = fields.Integer(required=True, default=1)
    record_count = fields.Integer(compute="_compute_record_count", string="Records to Re-sequence")
    last_run_at = fields.Datetime(string="Run At", readonly=True, copy=False)
    last_run_count = fields.Integer(string="Run Count", readonly=True, copy=False)
    executed_by_id = fields.Many2one(
        "res.users",
        string="Executed By",
        readonly=True,
        copy=False,
    )

    def write(self, vals):
        if not self.env.context.get("resequence_internal_write"):
            for manager in self:
                if manager.state == "done":
                    raise UserError(_("A completed re-sequence manager cannot be modified."))
                if manager.state == "confirm":
                    raise UserError(_("A confirmed re-sequence manager cannot be modified."))
        return super().write(vals)

    def unlink(self):
        if any(manager.state == "done" for manager in self):
            raise UserError(_("A completed re-sequence manager cannot be deleted."))
        return super().unlink()

    @api.depends("model_id", "company_id", "sequence_scope", "record_domain")
    def _compute_record_count(self):
        for manager in self:
            manager.record_count = 0
            if not manager.model_name:
                continue
            model_class = self.env.registry.get(manager.model_name)
            if not model_class:
                continue
            try:
                records = self.env[manager.model_name].sudo()
                if manager.sequence_scope == "company" and manager.company_id:
                    records = records.with_company(manager.company_id)
                manager.record_count = records.search_count(manager._get_record_domain())
            except Exception:
                # The domain widget may temporarily contain an incomplete expression.
                manager.record_count = 0

    def _get_record_domain(self):
        self.ensure_one()
        try:
            domain = safe_eval(self.record_domain or "[]", {})
            expression.normalize_domain(domain)
        except Exception as error:
            raise ValidationError(_(
                "The record filter is not a valid domain: %(error)s",
                error=error,
            )) from error
        if self.sequence_scope == "company":
            domain = expression.AND([
                domain,
                [("company_id", "=", self.company_id.id)],
            ])
        return domain

    def _find_company_sequence(self):
        self.ensure_one()
        if not self.model_id:
            return self.env["ir.sequence"]
        company_id = self.company_id.id if self.sequence_scope == "company" else False
        sequence_model = self.env["ir.sequence"]
        if self.sequence_scope == "company" and self.company_id:
            sequence_model = sequence_model.with_company(self.company_id)
        return sequence_model.search([
            ("code", "=", self.model_id.model),
            ("company_id", "=", company_id),
            ("active", "=", True),
        ], limit=1)

    @api.onchange("sequence_scope")
    def _onchange_sequence_scope(self):
        if self.sequence_scope == "global":
            self.company_id = False
        elif not self.company_id:
            self.company_id = self.env.company
        self.sequence_id = self._find_company_sequence()

    @api.onchange("company_id")
    def _onchange_company_id(self):
        if self.sequence_scope == "global":
            self.company_id = False
        self.sequence_id = self._find_company_sequence()

    @api.onchange("model_id")
    def _onchange_model_id(self):
        self.sequence_field_id = False
        self.date_field_id = False
        self.sequence_id = False
        self.record_domain = "[]"
        if not self.model_id:
            return
        model_fields = self.env["ir.model.fields"]
        self.sequence_field_id = model_fields.search([
            ("model_id", "=", self.model_id.id),
            ("name", "=", "name"),
            ("ttype", "=", "char"),
            ("store", "=", True),
            ("compute", "=", False),
            ("related", "=", False),
        ], limit=1)
        for field_name in ("date_order", "date", "create_date"):
            self.date_field_id = model_fields.search([
                ("model_id", "=", self.model_id.id),
                ("name", "=", field_name),
                ("ttype", "in", ("date", "datetime")),
                ("store", "=", True),
            ], limit=1)
            if self.date_field_id:
                break
        self.sequence_id = self._find_company_sequence()

    @api.onchange("order_by")
    def _onchange_order_by(self):
        if self.order_by == "id":
            self.date_field_id = False

    @api.constrains(
        "sequence_field_id", "date_field_id", "model_id", "order_by",
        "start_number", "sequence_scope", "company_id", "sequence_id", "record_domain",
    )
    def _check_configuration(self):
        for manager in self:
            if manager.start_number < 1:
                raise ValidationError(_("The start number must be at least 1."))
            if manager.sequence_field_id and manager.sequence_field_id.model_id != manager.model_id:
                raise ValidationError(_("The sequence field must belong to the selected model."))
            if manager.order_by == "date" and not manager.date_field_id:
                raise ValidationError(_("Select a date field when ordering by date."))
            if manager.date_field_id and manager.date_field_id.model_id != manager.model_id:
                raise ValidationError(_("The date field must belong to the selected model."))
            if manager.sequence_scope == "company":
                if not manager.company_id:
                    raise ValidationError(_("Select a company for a company-specific manager."))
                if manager.sequence_id and manager.sequence_id.company_id != manager.company_id:
                    raise ValidationError(_("The connected sequence must belong to the manager's company."))
            else:
                if manager.company_id:
                    raise ValidationError(_("A global manager cannot have a company."))
                if manager.sequence_id and manager.sequence_id.company_id:
                    raise ValidationError(_("A global manager requires a sequence without a company."))
            if manager.model_id:
                domain = manager._get_record_domain()
                try:
                    self.env[manager.model_name].sudo().search(domain, limit=1)
                except Exception as error:
                    raise ValidationError(_(
                        "The record filter cannot be applied to %(model)s: %(error)s",
                        model=manager.model_id.display_name,
                        error=error,
                    )) from error

    def _check_company_configuration(self):
        self.ensure_one()
        if self.sequence_scope == "global":
            if self.sequence_id.company_id:
                raise UserError(_("Select a global sequence without a company."))
            return
        if self.company_id not in self.env.user.company_ids:
            raise UserError(_("You do not have access to the selected company."))
        target_model = self.env[self.model_name]
        company_field = target_model._fields.get("company_id")
        if not company_field or not company_field.store or company_field.comodel_name != "res.company":
            raise UserError(_(
                "The selected model must have a stored Company field to guarantee company-wise re-sequencing."
            ))
        if self.sequence_id.company_id != self.company_id:
            raise UserError(_("Select a sequence that belongs to the selected company."))

    def _get_records(self):
        self.ensure_one()
        order_field = self.date_field_id.name if self.order_by == "date" else "id"
        # ID is a deterministic tie-breaker when several records share a date.
        order = "%s %s, id %s" % (order_field, self.direction, self.direction)
        records = self.env[self.model_name].sudo()
        if self.sequence_scope == "company":
            records = records.with_company(self.company_id)
        return records.search(self._get_record_domain(), order=order)

    def action_view_records(self):
        self.ensure_one()
        if self.state != "confirm":
            raise UserError(_("Records can only be previewed for a confirmed re-sequence manager."))
        records = self._get_records()
        return {
            "type": "ir.actions.act_window",
            "name": _("Records to Re-sequence"),
            "res_model": self.model_name,
            "view_mode": "tree,form",
            "domain": [("id", "in", records.ids)],
            "context": {"create": False},
        }

    def _record_for_write(self, record):
        if self.sequence_scope != "global":
            return record
        company_field = record._fields.get("company_id")
        if company_field and company_field.comodel_name == "res.company" and record.company_id:
            return record.with_company(record.company_id)
        return record

    def _sequence_date(self, record):
        if self.order_by != "date":
            return None
        value = record[self.date_field_id.name]
        return value or None

    def action_confirm(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only Settings administrators can confirm a re-sequence manager."))
        if self.state != "draft":
            raise UserError(_("Only a draft re-sequence manager can be confirmed."))
        self._check_configuration()
        self._check_company_configuration()
        self.with_context(resequence_internal_write=True).write({"state": "confirm"})
        return True

    def action_draft(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only Settings administrators can reset a re-sequence manager to draft."))
        if self.state != "confirm":
            raise UserError(_("Only a confirmed re-sequence manager can be reset to draft."))
        self.with_context(resequence_internal_write=True).write({"state": "draft"})
        return True

    def action_resequence(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only Settings administrators can re-sequence records."))
        if self.state != "confirm":
            raise UserError(_("Only a confirmed re-sequence manager can be run."))
        self._check_configuration()
        self._check_company_configuration()
        return {
            "type": "ir.actions.act_window",
            "name": _("Confirm Re-sequencing"),
            "res_model": "odoo.resequence.confirmation.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_manager_id": self.id,
                "default_record_count": self.record_count,
            },
        }

    def _run_resequence(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only Settings administrators can re-sequence records."))
        if self.state != "confirm":
            raise UserError(_("Only a confirmed re-sequence manager can be run."))
        self._check_configuration()
        self._check_company_configuration()

        records = self._get_records()
        if not records:
            raise UserError(_("There are no records to re-sequence."))

        sequence_field = self.sequence_field_id.name
        sequence = (
            self.sequence_id.with_company(self.company_id)
            if self.sequence_scope == "company"
            else self.sequence_id
        )
        run_token = uuid.uuid4().hex
        # Free unique-constrained values before assigning numbers that may already exist.
        for record in records:
            self._record_for_write(record).with_context(tracking_disable=True).write({
                sequence_field: "__resequence_%s_%s" % (run_token, record.id),
            })
        # Persist the collision-safe placeholders before assigning final values.
        # Without this flush, the ORM can merge both phases into one SQL update;
        # swapping existing unique values (for example stock picking names) then
        # violates the unique constraint before all rows have been updated.
        records.flush_recordset([sequence_field])

        reset_sequences = self.env["ir.sequence"].browse()
        reset_ranges = self.env["ir.sequence.date_range"].browse()
        for record in records:
            sequence_date = self._sequence_date(record)
            current = sequence._get_current_sequence(sequence_date)
            if current._name == "ir.sequence" and current not in reset_sequences:
                current.number_next_actual = self.start_number
                reset_sequences |= current
            elif current._name == "ir.sequence.date_range" and current not in reset_ranges:
                current.number_next_actual = self.start_number
                reset_ranges |= current
            new_value = sequence.next_by_id(sequence_date=sequence_date)
            self._record_for_write(record).with_context(tracking_disable=True).write({
                sequence_field: new_value,
            })

        self.with_context(resequence_internal_write=True).write({
            "state": "done",
            "last_run_at": fields.Datetime.now(),
            "last_run_count": len(records),
            "executed_by_id": self.env.user.id,
        })
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Re-sequencing complete"),
                "message": _("%(count)s records were re-sequenced.", count=len(records)),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }
