# Adds enquiry categories and customer tags to the data loaded when the POS opens.
# Product categories (product.category) are already loaded by point_of_sale.
from odoo import api, models


class PosSession(models.Model):
    _inherit = "pos.session"

    @api.model
    def _load_pos_data_models(self, config):
        return super()._load_pos_data_models(config) + [
            "pos.enquiry.category",
            "res.partner.category",
        ]