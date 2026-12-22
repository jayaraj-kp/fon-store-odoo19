# Your own list of enquiry types, managed from the backend.
# It inherits pos.load.mixin so the POS can download it for the popup dropdown.
from odoo import api, fields, models


class PosEnquiryCategory(models.Model):
    _name = "pos.enquiry.category"
    _inherit = ["pos.load.mixin"]
    _description = "POS Enquiry Category"
    _order = "sequence, name"

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    # Archive old categories instead of deleting them.
    active = fields.Boolean(default=True)
    # Ticked on "Others": the cashier must then type what it is.
    is_other = fields.Boolean(string="Ask to Specify")

    @api.model
    def _load_pos_data_fields(self, config):
        # Only send the fields the popup actually uses.
        return ["id", "name", "sequence", "is_other"]
