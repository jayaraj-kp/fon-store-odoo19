# Lets the POS download the customer tags (the "Tags" field on contacts).
from odoo import api, models


class ResPartnerCategory(models.Model):
    _name = "res.partner.category"
    _inherit = ["res.partner.category", "pos.load.mixin"]

    @api.model
    def _load_pos_data_fields(self, config):
        # display_name is the full path, e.g. "CUSTOMERS / MALAPPURAM / ...".
        return ["id", "display_name"]