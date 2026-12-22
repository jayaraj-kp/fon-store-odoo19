# The enquiry record itself: one row per customer request.
import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class PosEnquiry(models.Model):
    _name = "pos.enquiry"
    _description = "POS Enquiry"
    _order = "create_date desc, id desc"

    # Reference such as ENQ/00001, filled in by create() below.
    name = fields.Char(string="Reference", default="New", readonly=True, copy=False)
    customer_number = fields.Char(required=True, index=True)
    # Free text, so items you do not stock can be recorded too.
    product_name = fields.Char(required=True)
    product_category_id = fields.Many2one("product.category", string="Product Category")
    enquiry_category_id = fields.Many2one(
        "pos.enquiry.category", string="Enquiry Category",
        required=True, ondelete="restrict",
    )
    description = fields.Text()
    # Text typed when the enquiry category is "Others".
    is_other = fields.Boolean(related="enquiry_category_id.is_other")
    other_category = fields.Char(string="Other (specify)")
    # Customer found from the phone number; can also be set by hand.
    partner_id = fields.Many2one(
        "res.partner", string="Customer",
        compute="_compute_partner_id", store=True, readonly=False,
    )
    # The tags shown on that customer's contact form.
    partner_tag_ids = fields.Many2many(
        related="partner_id.category_id", string="Customer Tags",
    )
    state = fields.Selection(
        [("new", "New"), ("done", "Done")], default="new", required=True,
    )
    user_id = fields.Many2one(
        "res.users", string="Recorded By",
        default=lambda self: self.env.user, readonly=True,
    )
    config_id = fields.Many2one("pos.config", string="Point of Sale", readonly=True)
    company_id = fields.Many2one(
        "res.company", default=lambda self: self.env.company,
        required=True, readonly=True,
    )

    @api.depends("customer_number")
    def _compute_partner_id(self):
        """Match the customer on the last 10 digits, ignoring spaces and +91."""
        for enquiry in self:
            digits = re.sub(r"\D", "", enquiry.customer_number or "")[-10:]
            match = self.env["res.partner"]
            # Too few digits would match the wrong person.
            if len(digits) == 10:
                # "%9%8%7..." finds the digits even with spaces or dashes between them.
                candidates = match.search([
                    ("phone", "=like", "%" + "%".join(digits) + "%"),
                    ("company_id", "in", [False, enquiry.company_id.id]),
                ], order="id")
                # The search above is loose, so confirm each result exactly.
                match = candidates.filtered(
                    lambda c: re.sub(r"\D", "", c.phone)[-10:] == digits
                )[:1]
            enquiry.partner_id = match

    @api.constrains("enquiry_category_id", "other_category")
    def _check_other_category(self):
        for enquiry in self:
            if enquiry.is_other and not (enquiry.other_category or "").strip():
                raise ValidationError(_("Please specify the enquiry category."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # Use the shop's company when the enquiry comes from a POS.
            if vals.get("config_id"):
                config = self.env["pos.config"].browse(vals["config_id"])
                vals["company_id"] = config.company_id.id
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("pos.enquiry") or _("New")
        return super().create(vals_list)

    # Buttons on the backend form.
    def action_done(self):
        self.write({"state": "done"})

    def action_reopen(self):
        self.write({"state": "new"})
