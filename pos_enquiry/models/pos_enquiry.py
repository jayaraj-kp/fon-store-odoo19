# The enquiry record itself: one row per customer request.
from odoo import _, api, fields, models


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
