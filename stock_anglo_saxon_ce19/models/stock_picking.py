# -*- coding: utf-8 -*-
"""
stock_picking.py  (v10 - returns handled)

Creates Anglo-Saxon valuation journal entries for ALL four picking kinds.
The kind is detected from the picking's SOURCE / DESTINATION LOCATION USAGE,
not from picking_type_code, so returns are never confused with normal
receipts / deliveries (a return uses the same picking type as the original).

    KIND             FROM        TO          DEBIT                CREDIT
    ---------------  ----------  ----------  -------------------  -------------------
    receipt          supplier    internal    Stock Valuation      Stock Input (GRNI)
    delivery         internal    customer    Stock Output         Stock Valuation
    sale_return      customer    internal    Stock Valuation      Stock Output
    purchase_return  internal    supplier    Stock Input (GRNI)   Stock Valuation

Customer invoice (account_move.py fix) then clears the interim account:
    invoice:      DR COGS            / CR Stock Output
    credit note:  DR Stock Output    / CR COGS

Cost used:
    receipt          -> PO line price (same as before)
    delivery         -> product standard_price (same as before)
    sale_return      -> ORIGINAL posted delivery cost (fallback: standard_price)
    purchase_return  -> ORIGINAL posted receipt cost  (fallback: PO price)

Quantity used: DONE quantity (move.quantity) converted to the product UoM.

Entries are created from stock.picking._action_done (see pos_stock_picking.py),
which covers UI validation, immediate-transfer wizards, scheduler and API.
POS pickings are created from pos.order / pos.session hooks instead.
"""
import logging
from odoo import models, fields, api, _

_logger = logging.getLogger(__name__)

PERPETUAL_VALUES = frozenset({'real_time', 'perpetual', 'perpetual_invoicing'})

# (source location usage, destination location usage) -> kind
KIND_BY_USAGE = {
    ('supplier', 'internal'): 'receipt',
    ('internal', 'customer'): 'delivery',
    ('customer', 'internal'): 'sale_return',
    ('internal', 'supplier'): 'purchase_return',
}

# category field used for each account role
ACCOUNT_ATTRS = {
    'valuation': 'property_stock_valuation_account_id',
    'input': 'property_stock_account_input_categ_id',
    'output': 'property_stock_account_output_categ_id',
}

# dr / cr = account role to debit / credit
# field   = picking field that stores (and guards) the entry
ANGLO_KINDS = {
    'receipt': {
        'dr': 'valuation', 'cr': 'input',
        'field': 'receipt_journal_entry_ids',
        'ref': 'Stock Valuation',
    },
    'delivery': {
        'dr': 'output', 'cr': 'valuation',
        'field': 'delivery_journal_entry_ids',
        'ref': 'Stock Delivery Valuation',
    },
    'sale_return': {
        'dr': 'valuation', 'cr': 'output',
        'field': 'return_journal_entry_ids',
        'ref': 'Stock Sales Return Valuation',
    },
    'purchase_return': {
        'dr': 'input', 'cr': 'valuation',
        'field': 'return_journal_entry_ids',
        'ref': 'Stock Purchase Return Valuation',
    },
}


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # ── Receipt journal entries ──────────────────────────────────────────────
    receipt_journal_entry_ids = fields.Many2many(
        comodel_name='account.move',
        relation='stock_picking_anglo_saxon_move_rel',
        column1='picking_id',
        column2='move_id',
        string='Receipt Journal Entries',
        copy=False,
        readonly=True,
    )
    receipt_journal_entry_count = fields.Integer(
        compute='_compute_anglo_entry_counts',
        string='Receipt Entries',
    )

    # ── Delivery journal entries ─────────────────────────────────────────────
    delivery_journal_entry_ids = fields.Many2many(
        comodel_name='account.move',
        relation='stock_picking_delivery_anglo_saxon_rel',
        column1='picking_id',
        column2='move_id',
        string='Delivery Journal Entries',
        copy=False,
        readonly=True,
    )
    delivery_journal_entry_count = fields.Integer(
        compute='_compute_anglo_entry_counts',
        string='Delivery Entries',
    )

    # ── Return journal entries (sales return AND purchase return) ───────────
    return_journal_entry_ids = fields.Many2many(
        comodel_name='account.move',
        relation='stock_picking_return_anglo_saxon_rel',
        column1='picking_id',
        column2='move_id',
        string='Return Journal Entries',
        copy=False,
        readonly=True,
    )
    return_journal_entry_count = fields.Integer(
        compute='_compute_anglo_entry_counts',
        string='Return Entries',
    )

    @api.depends(
        'receipt_journal_entry_ids',
        'delivery_journal_entry_ids',
        'return_journal_entry_ids',
    )
    def _compute_anglo_entry_counts(self):
        for rec in self:
            # sudo() - warehouse/POS users lack accounting access
            rec_sudo = rec.sudo()
            rec.receipt_journal_entry_count = len(rec_sudo.receipt_journal_entry_ids)
            rec.delivery_journal_entry_count = len(rec_sudo.delivery_journal_entry_ids)
            rec.return_journal_entry_count = len(rec_sudo.return_journal_entry_ids)

    # ── Kind detection ───────────────────────────────────────────────────────
    def _anglo_kind(self):
        """
        Return 'receipt' | 'delivery' | 'sale_return' | 'purchase_return'
        or None (internal moves, drop-ship, etc. need no valuation entry).
        """
        self.ensure_one()
        return KIND_BY_USAGE.get(
            (self.location_id.usage, self.location_dest_id.usage)
        )

    # ── Safe wrapper (used by _action_done and POS hooks) ───────────────────
    def _try_create_anglo_saxon_entry(self):
        """
        Create the valuation entry inside a savepoint. A failure never blocks
        the warehouse / POS operation, but it is logged AND written to the
        picking chatter so it does not go unnoticed.
        """
        for picking in self:
            try:
                with self.env.cr.savepoint():
                    picking._create_anglo_saxon_entry()
            except Exception as exc:
                _logger.error(
                    "Anglo-Saxon: failed for picking '%s'", picking.name,
                    exc_info=True,
                )
                try:
                    picking.sudo().message_post(
                        body=_(
                            "Anglo-Saxon valuation entry could NOT be created: %s"
                        ) % exc,
                    )
                except Exception:
                    _logger.warning(
                        "Anglo-Saxon: could not post chatter note on '%s'",
                        picking.name, exc_info=True,
                    )

    # ── Main entry builder ───────────────────────────────────────────────────
    def _create_anglo_saxon_entry(self):
        """
        Build, post and link the valuation entry for this picking.
        Idempotent: if the guard field already has an entry, nothing is done.
        """
        self.ensure_one()
        Move = self.env['account.move']

        kind = self._anglo_kind()
        if not kind:
            return Move

        cfg = ANGLO_KINDS[kind]
        picking = self.sudo()

        # Guard - prevents duplicates (non-admin users cannot read account.move
        # without sudo, so the guard must run on the sudo record).
        if picking[cfg['field']]:
            return picking[cfg['field']]

        company = picking.company_id
        currency = company.currency_id
        analytic = picking._get_analytic_from_picking()
        partner = picking.partner_id.commercial_partner_id
        line_vals = []

        for move in picking.move_ids.filtered(
                lambda m: m.state == 'done' and m.quantity):
            product = move.product_id
            categ = product.categ_id.with_company(company)

            if not picking._is_perpetual(categ):
                continue

            accounts = {
                role: getattr(categ, attr, False)
                for role, attr in ACCOUNT_ATTRS.items()
            }
            dr_account = accounts[cfg['dr']]
            cr_account = accounts[cfg['cr']]
            if not dr_account or not cr_account:
                _logger.warning(
                    "Anglo-Saxon (%s): account(s) missing on category '%s' "
                    "(need %s and %s) - skipping '%s'.",
                    kind, categ.name, cfg['dr'], cfg['cr'], product.name,
                )
                continue

            # DONE quantity, converted to the product's own UoM
            qty = move.product_uom._compute_quantity(
                move.quantity, product.uom_id)
            unit_cost = picking._get_unit_cost(kind, move, accounts)
            value = currency.round(unit_cost * qty)

            if value <= 0.0:
                _logger.debug(
                    "Anglo-Saxon (%s): zero value for '%s' - skipping.",
                    kind, product.name,
                )
                continue

            desc = _('%(picking)s — %(product)s') % {
                'picking': picking.name,
                'product': product.display_name,
            }
            _logger.info(
                "Anglo-Saxon (%s): picking='%s' product='%s' qty=%s "
                "unit_cost=%s value=%s DR=%s CR=%s",
                kind, picking.name, product.name, qty, unit_cost, value,
                dr_account.code, cr_account.code,
            )

            common = {
                'name': desc,
                'product_id': product.id,
                'product_uom_id': product.uom_id.id,
                'quantity': qty,
                'partner_id': partner.id,
            }
            if analytic:
                common['analytic_distribution'] = {str(analytic.id): 100.0}

            line_vals += [
                dict(common, account_id=dr_account.id,
                     debit=value, credit=0.0),
                dict(common, account_id=cr_account.id,
                     debit=0.0, credit=value),
            ]

        if not line_vals:
            _logger.info(
                "Anglo-Saxon (%s): no lines to post for '%s'.",
                kind, picking.name,
            )
            return Move

        journal = picking._get_stock_journal()
        if not journal:
            _logger.warning(
                "Anglo-Saxon (%s): no stock journal found for picking '%s'. "
                "Set Stock Journal on the product category.",
                kind, picking.name,
            )
            return Move

        entry = Move.sudo().create({
            'move_type': 'entry',
            'journal_id': journal.id,
            'partner_id': partner.id,
            'date': fields.Date.context_today(picking, picking.date_done),
            'ref': _('%(label)s: %(picking)s') % {
                'label': cfg['ref'], 'picking': picking.name,
            },
            'line_ids': [(0, 0, v) for v in line_vals],
            'company_id': company.id,
        })
        entry.action_post()
        picking[cfg['field']] = [(4, entry.id)]
        _logger.info(
            "Anglo-Saxon (%s): created entry '%s' for picking '%s'.",
            kind, entry.name, picking.name,
        )
        return entry

    # ── COST HELPERS ─────────────────────────────────────────────────────────
    def _get_unit_cost(self, kind, move, accounts):
        if kind == 'receipt':
            return self._get_unit_cost_receipt(move)
        if kind == 'delivery':
            return self._get_unit_cost_delivery(move)
        if kind == 'sale_return':
            return self._get_unit_cost_sale_return(move, accounts)
        return self._get_unit_cost_purchase_return(move, accounts)

    def _get_unit_cost_receipt(self, stock_move):
        """
        Cost for a purchase receipt line: the confirmed PO line price, so the
        GRNI credit matches what the vendor bill will clear.

        (standard_price is NOT used first: for AVCO it is already re-averaged
        by the time this runs.)

        Fallbacks: stock_move.price_unit, then product.standard_price.
        """
        po_line = getattr(stock_move, 'purchase_line_id', False)
        if po_line and po_line.price_subtotal > 0 and po_line.product_uom_qty:
            # untaxed, after discount, per product UoM, in company currency
            unit = po_line.price_subtotal / po_line.product_uom_qty
            return po_line.currency_id._convert(
                unit, self.company_id.currency_id, self.company_id,
                fields.Date.context_today(self, self.date_done), round=False)

        move_price = getattr(stock_move, 'price_unit', 0.0)
        if move_price and move_price > 0:
            return move_price

        return stock_move.product_id.standard_price or 0.0

    def _get_unit_cost_delivery(self, stock_move):
        """Cost for a delivery line: current product standard_price."""
        return stock_move.product_id.standard_price or 0.0

    def _get_origin_pickings(self, move):
        """
        Pickings the returned goods originally came from:
          - the picking of move.origin_returned_move_id (return wizard)
          - for POS refunds, the pickings of the refunded POS order(s)
        """
        pickings = move.origin_returned_move_id.picking_id
        if 'pos_order_id' in self._fields and self.pos_order_id:
            order = self.pos_order_id
            refunded = (
                getattr(order, 'refunded_order_ids', False)
                or getattr(order, 'refunded_order_id', False)
            )
            if refunded:
                pickings |= refunded.mapped('picking_ids')
        return pickings

    @api.model
    def _posted_unit_cost(self, pickings, field, product, account, side):
        """
        Unit cost actually POSTED on the original valuation entry:
        sum(side amount) / sum(quantity) over the lines of `product` on
        `account`. Returns 0.0 if nothing usable is found.
        """
        for entry in pickings.sudo()[field]:
            lines = entry.line_ids.filtered(
                lambda l: l.product_id == product
                and l.account_id == account
                and l[side] > 0
                and l.quantity
            )
            if lines:
                qty = sum(lines.mapped('quantity'))
                amount = sum(lines.mapped(side))
                if qty > 0:
                    return amount / qty
        return 0.0

    def _get_unit_cost_sale_return(self, move, accounts):
        """
        Customer return: reverse at the cost the DELIVERY was posted at
        (DR Stock Output line of the original delivery entry), so the return
        cancels the delivery exactly even if the average cost has moved.
        """
        origin_pickings = self._get_origin_pickings(move)
        cost = self._posted_unit_cost(
            origin_pickings, 'delivery_journal_entry_ids',
            move.product_id, accounts['output'], 'debit',
        )
        if cost > 0:
            return cost
        _logger.warning(
            "Anglo-Saxon (sale_return): original delivery cost not found for "
            "'%s' on '%s' - using standard_price.",
            move.product_id.name, self.name,
        )
        return self._get_unit_cost_delivery(move)

    def _get_unit_cost_purchase_return(self, move, accounts):
        """
        Vendor return: reverse at the cost the RECEIPT was posted at
        (CR Stock Input/GRNI line of the original receipt entry).
        Fallbacks: original PO line price, move price_unit, standard_price.
        """
        origin_pickings = self._get_origin_pickings(move)
        cost = self._posted_unit_cost(
            origin_pickings, 'receipt_journal_entry_ids',
            move.product_id, accounts['input'], 'credit',
        )
        if cost > 0:
            return cost

        po_line = (
            getattr(move, 'purchase_line_id', False)
            or getattr(move.origin_returned_move_id, 'purchase_line_id', False)
        )
        if po_line and po_line.price_unit > 0:
            return po_line.price_unit

        move_price = abs(getattr(move, 'price_unit', 0.0) or 0.0)
        if move_price > 0:
            return move_price

        return move.product_id.standard_price or 0.0

    # ── OTHER HELPERS ────────────────────────────────────────────────────────
    def _is_perpetual(self, categ):
        """
        True if category uses perpetual (real-time) valuation.
        Odoo 19 stores company_dependent selection fields as JSONB
        ({"1": "real_time"}); handle both dict and plain string.
        """
        val = categ.property_valuation
        if not val:
            return False
        if isinstance(val, dict):
            val_str = next(iter(val.values()), '') if val else ''
        else:
            val_str = str(val)
        return val_str in PERPETUAL_VALUES

    def _get_stock_journal(self):
        """
        Stock journal, in order of preference:
        1. property_stock_journal from the product category.
        2. A general journal with 'Stock' in its name for this company.
        3. Any general journal for this company (last resort).
        """
        for move in self.move_ids.filtered(lambda m: m.state == 'done'):
            journal = getattr(move.product_id.categ_id, 'property_stock_journal', False)
            if journal:
                return journal

        Journal = self.env['account.journal']
        return (
            Journal.search([
                ('type', '=', 'general'),
                ('name', 'ilike', 'Stock'),
                ('company_id', '=', self.company_id.id),
            ], limit=1)
            or Journal.search([
                ('type', '=', 'general'),
                ('company_id', '=', self.company_id.id),
            ], limit=1)
        )

    def _get_analytic_from_picking(self):
        """
        Warehouse analytic account, resolved from the picking itself:
        1. picking_type_id -> warehouse_id -> analytic_account_id
        2. the INTERNAL-side location (for returns the source is the customer /
           supplier, so the destination is used) matched against warehouses
        3. env.user default warehouse (last resort)
        """
        self.ensure_one()

        # Strategy 1
        wh = getattr(self.picking_type_id, 'warehouse_id', False)
        if wh and getattr(wh, 'analytic_account_id', False):
            return wh.analytic_account_id

        # Strategy 2 - use whichever side is the internal (warehouse) location
        loc = self.location_id
        if loc.usage != 'internal':
            loc = self.location_dest_id
        if loc:
            warehouses = self.env['stock.warehouse'].sudo().search([
                ('analytic_account_id', '!=', False),
                ('company_id', '=', self.company_id.id),
            ])
            for wh in warehouses:
                if loc.id == wh.lot_stock_id.id or loc._child_of(wh.view_location_id):
                    return wh.analytic_account_id

        # Strategy 3
        user = self.env.user
        for fname in ('property_warehouse_id', 'default_warehouse_id', 'warehouse_id'):
            if fname in user._fields:
                wh = getattr(user, fname, False)
                if wh and getattr(wh, 'analytic_account_id', False):
                    return wh.analytic_account_id

        _logger.warning(
            "Anglo-Saxon analytic: none found for picking '%s'. Set "
            "analytic_account_id on the warehouse.", self.name,
        )
        return False

    # ── Smart buttons ────────────────────────────────────────────────────────
    def _action_view_anglo_entries(self, title, moves):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', moves.ids)],
            'context': {'default_move_type': 'entry'},
        }

    def action_view_receipt_journal_entries(self):
        return self._action_view_anglo_entries(
            _('Receipt Journal Entries'), self.receipt_journal_entry_ids)

    def action_view_delivery_journal_entries(self):
        return self._action_view_anglo_entries(
            _('Delivery Journal Entries'), self.delivery_journal_entry_ids)

    def action_view_return_journal_entries(self):
        return self._action_view_anglo_entries(
            _('Return Journal Entries'), self.return_journal_entry_ids)

# the above code is added for sales return and purchase return receipts/deliveries entry perfecting


# # -*- coding: utf-8 -*-
# """
# stock_picking.py
#
# Creates Anglo-Saxon journal entries at:
#   1. PURCHASE RECEIPT validation:
#        DR  110100  Stock Valuation
#        CR  230300  Stock Interim (Received) / GRNI
#
#   2. DELIVERY (SALES) validation:
#        DR  121200  Stock Interim (Delivered)
#        CR  110100  Stock Valuation
#
# Then when Customer Invoice is confirmed (standard Odoo 19 + account_move.py fix):
#        DR  600000  Expenses (COGS)
#        CR  121200  Stock Interim (Delivered)   ← clears the interim
#
# All accounts are read from stock_account_category_fix fields on product.category.
#
# Notes on Odoo 19 CE:
#   - property_valuation is stored as JSONB: {"1": "real_time"} — handled in _is_perpetual().
#   - sudo() is required in button_validate guard and entry creation to handle
#     warehouse/POS users who lack accounting access.
#   - _action_done fallback handles non-POS programmatic picking validation
#     (scheduler, automated actions). POS pickings are handled by pos_stock_picking.py.
# """
# import logging
# from odoo import models, fields, api, _
#
# _logger = logging.getLogger(__name__)
#
# PERPETUAL_VALUES = frozenset({'real_time', 'perpetual', 'perpetual_invoicing'})
#
#
# # ── Analytic helpers (warehouse from picking, not env.user) ──────────────────
#
# def _get_analytic_from_picking(picking):
#     """
#     Resolve the warehouse analytic account from the picking itself.
#
#     Priority:
#     1. picking_type_id → warehouse_id → analytic_account_id
#     2. Source location → match against all warehouses' locations
#     3. env.user default warehouse (last resort for UI-triggered validations)
#
#     Strategies 1 & 2 are preferred over env.user because POS/background
#     processes run as Administrator whose default warehouse may differ.
#     """
#     if not picking:
#         return False
#
#     # Strategy 1: picking_type_id → warehouse_id (most direct)
#     picking_type = picking.picking_type_id
#     if picking_type:
#         wh = getattr(picking_type, 'warehouse_id', False)
#         if wh:
#             analytic = getattr(wh, 'analytic_account_id', False)
#             if analytic:
#                 _logger.info(
#                     "Anglo-Saxon analytic [S1]: picking[%s] → wh[%s] → %s",
#                     picking.name, wh.name, analytic.name,
#                 )
#                 return analytic
#             else:
#                 _logger.info(
#                     "Anglo-Saxon analytic [S1]: picking[%s] → wh[%s] has NO analytic_account_id set",
#                     picking.name, wh.name,
#                 )
#         else:
#             _logger.info(
#                 "Anglo-Saxon analytic [S1]: picking[%s] → picking_type[%s] has no warehouse_id",
#                 picking.name, picking_type.name,
#             )
#
#     # Strategy 2: source location → match against warehouses
#     src = picking.location_id
#     if src:
#         warehouses = picking.env['stock.warehouse'].search([
#             ('analytic_account_id', '!=', False),
#             ('company_id', '=', picking.company_id.id),
#         ])
#         _logger.info(
#             "Anglo-Saxon analytic [S2]: picking[%s] → searching %s warehouses with analytic",
#             picking.name, len(warehouses),
#         )
#         for wh in warehouses:
#             if src.id == wh.lot_stock_id.id or src._child_of(wh.view_location_id):
#                 _logger.info(
#                     "Anglo-Saxon analytic [S2]: picking[%s] → loc[%s] → wh[%s] → %s",
#                     picking.name, src.name, wh.name, wh.analytic_account_id.name,
#                 )
#                 return wh.analytic_account_id
#
#     # Strategy 3: env.user default warehouse (UI-triggered fallback)
#     _WAREHOUSE_FIELDS = ('property_warehouse_id', 'default_warehouse_id', 'warehouse_id')
#     user = picking.env.user
#     for fname in _WAREHOUSE_FIELDS:
#         if fname in user._fields:
#             wh = getattr(user, fname, False)
#             if wh and getattr(wh, 'analytic_account_id', False):
#                 _logger.info(
#                     "Anglo-Saxon analytic [S3/user]: picking[%s] → user[%s] → wh[%s] → %s",
#                     picking.name, user.login, wh.name, wh.analytic_account_id.name,
#                 )
#                 return wh.analytic_account_id
#
#     _logger.warning(
#         "Anglo-Saxon analytic: NO analytic found for picking[%s] "
#         "(picking_type=%s, location=%s, user=%s). "
#         "Set analytic_account_id on the warehouse in Inventory → Configuration → Warehouses.",
#         picking.name,
#         picking.picking_type_id.name if picking.picking_type_id else 'None',
#         picking.location_id.name if picking.location_id else 'None',
#         picking.env.user.login,
#     )
#     return False
#
#
# def _stamp_analytic_on_entry(entry, analytic, label=''):
#     """
#     Stamp analytic_distribution on all lines of a posted account.move.
#     Uses sudo() + context flags to bypass the posted-move write restriction.
#     Idempotent — skips lines that already carry this analytic.
#     """
#     if not entry or not analytic:
#         return
#     key = str(analytic.id)
#     for line in entry.line_ids.filtered(lambda l: l.account_id):
#         existing = line.analytic_distribution or {}
#         if key not in existing:
#             new_dist = {**existing, key: 100.0}
#             try:
#                 line.sudo().with_context(
#                     check_move_validity=False,
#                     skip_account_move_synchronization=True,
#                 ).analytic_distribution = new_dist
#                 _logger.info(
#                     "Anglo-Saxon analytic: %s → %s line %s (account %s)",
#                     analytic.name, label, line.id, line.account_id.code,
#                 )
#             except Exception:
#                 _logger.warning(
#                     "Anglo-Saxon analytic: could not stamp %s line %s",
#                     label, line.id, exc_info=True,
#                 )
#
#
# class StockPicking(models.Model):
#     _inherit = 'stock.picking'
#
#     # ── Receipt journal entries ──────────────────────────────────────────────
#     receipt_journal_entry_ids = fields.Many2many(
#         comodel_name='account.move',
#         relation='stock_picking_anglo_saxon_move_rel',
#         column1='picking_id',
#         column2='move_id',
#         string='Receipt Journal Entries',
#         copy=False,
#         readonly=True,
#     )
#     receipt_journal_entry_count = fields.Integer(
#         compute='_compute_receipt_journal_entry_count',
#         string='Receipt Entries',
#     )
#
#     # ── Delivery journal entries ─────────────────────────────────────────────
#     delivery_journal_entry_ids = fields.Many2many(
#         comodel_name='account.move',
#         relation='stock_picking_delivery_anglo_saxon_rel',
#         column1='picking_id',
#         column2='move_id',
#         string='Delivery Journal Entries',
#         copy=False,
#         readonly=True,
#     )
#     delivery_journal_entry_count = fields.Integer(
#         compute='_compute_delivery_journal_entry_count',
#         string='Delivery Entries',
#     )
#
#     @api.depends('receipt_journal_entry_ids')
#     def _compute_receipt_journal_entry_count(self):
#         for rec in self:
#             # sudo() — warehouse/POS users lack accounting access
#             rec.receipt_journal_entry_count = len(rec.sudo().receipt_journal_entry_ids)
#
#     @api.depends('delivery_journal_entry_ids')
#     def _compute_delivery_journal_entry_count(self):
#         for rec in self:
#             rec.delivery_journal_entry_count = len(rec.sudo().delivery_journal_entry_ids)
#
#     # ── button_validate ──────────────────────────────────────────────────────
#     def button_validate(self):
#         """
#         Create Anglo-Saxon journal entries after receipt or delivery validation.
#         Called when a user manually validates from the UI.
#         """
#         res = super().button_validate()
#         for picking in self:
#             if picking.state != 'done':
#                 continue
#             try:
#                 # sudo() for the guard — non-admin users cannot read account.move
#                 # without it, the guard always returns empty and creates duplicates.
#                 picking_sudo = picking.sudo()
#
#                 if picking.picking_type_code == 'incoming' \
#                         and not picking_sudo.receipt_journal_entry_ids:
#                     picking._create_receipt_valuation_entry()
#
#                 elif picking.picking_type_code == 'outgoing' \
#                         and not picking_sudo.delivery_journal_entry_ids:
#                     picking._create_delivery_valuation_entry()
#
#             except Exception:
#                 _logger.error(
#                     "Anglo-Saxon: Failed for picking '%s'",
#                     picking.name, exc_info=True,
#                 )
#         return res
#
#     # ── PURCHASE RECEIPT ─────────────────────────────────────────────────────
#     # DR  Stock Valuation   (110100)
#     # CR  Stock Input/GRNI  (230300)
#     # ────────────────────────────────────────────────────────────────────────
#     def _create_receipt_valuation_entry(self):
#         self.ensure_one()
#         line_vals = []
#
#         for stock_move in self.move_ids.filtered(lambda m: m.state == 'done'):
#             product = stock_move.product_id
#             categ = product.categ_id
#
#             if not self._is_perpetual(categ):
#                 continue
#
#             valuation_account = getattr(categ, 'property_stock_valuation_account_id', False)
#             input_account = getattr(categ, 'property_stock_account_input_categ_id', False)
#
#             if not valuation_account or not input_account:
#                 _logger.warning(
#                     "Anglo-Saxon (Receipt): Accounts missing on category '%s' "
#                     "— skipping product '%s'. "
#                     "Set Stock Valuation Account and Stock Input Account on the category.",
#                     categ.name, product.name,
#                 )
#                 continue
#
#             unit_cost = self._get_unit_cost_receipt(stock_move)
#             qty = stock_move.product_uom_qty
#             value = round(unit_cost * qty, 2)
#
#             if value <= 0.0:
#                 _logger.debug(
#                     "Anglo-Saxon (Receipt): zero value for '%s' — skipping.",
#                     product.name,
#                 )
#                 continue
#
#             desc = _('%(picking)s — %(product)s') % {
#                 'picking': self.name,
#                 'product': product.display_name,
#             }
#
#             _logger.info(
#                 "Anglo-Saxon (Receipt): picking='%s' product='%s' qty=%s "
#                 "unit_cost=%s value=%s  DR=%s  CR=%s",
#                 self.name, product.name, qty, unit_cost, value,
#                 valuation_account.code, input_account.code,
#             )
#
#             line_vals += [
#                 {   # DR Stock Valuation
#                     'name': desc,
#                     'account_id': valuation_account.id,
#                     'debit': value,
#                     'credit': 0.0,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#                 {   # CR Stock Interim Received (GRNI)
#                     'name': desc,
#                     'account_id': input_account.id,
#                     'debit': 0.0,
#                     'credit': value,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#             ]
#
#         if not line_vals:
#             _logger.info("Anglo-Saxon (Receipt): no lines to post for '%s'.", self.name)
#             return
#
#         journal = self._get_stock_journal()
#         if not journal:
#             _logger.warning(
#                 "Anglo-Saxon (Receipt): No stock journal found for picking '%s'. "
#                 "Set Stock Journal on the product category.",
#                 self.name,
#             )
#             return
#
#         entry = self.env['account.move'].sudo().create({
#             'move_type': 'entry',
#             'journal_id': journal.id,
#             'date': self.date_done or fields.Date.context_today(self),
#             'ref': _('Stock Valuation: %s') % self.name,
#             'line_ids': [(0, 0, v) for v in line_vals],
#             'company_id': self.company_id.id,
#         })
#         entry.sudo().action_post()
#         self.sudo().receipt_journal_entry_ids = [(4, entry.id)]
#         _logger.info(
#             "Anglo-Saxon (Receipt): Created entry '%s' for picking '%s'.",
#             entry.name, self.name,
#         )
#         # Stamp warehouse analytic immediately — at this point the entry is
#         # posted and linked, so all lines exist and can be tagged.
#         analytic = _get_analytic_from_picking(self)
#         if analytic:
#             _stamp_analytic_on_entry(
#                 entry, analytic,
#                 label='receipt_%s' % self.name,
#             )
#
#     # ── DELIVERY / SALES ─────────────────────────────────────────────────────
#     # DR  Stock Interim Delivered  (121200)
#     # CR  Stock Valuation          (110100)
#     # ────────────────────────────────────────────────────────────────────────
#     def _create_delivery_valuation_entry(self):
#         self.ensure_one()
#         line_vals = []
#
#         for stock_move in self.move_ids.filtered(lambda m: m.state == 'done'):
#             product = stock_move.product_id
#             categ = product.categ_id
#
#             if not self._is_perpetual(categ):
#                 continue
#
#             valuation_account = getattr(categ, 'property_stock_valuation_account_id', False)
#             output_account = getattr(categ, 'property_stock_account_output_categ_id', False)
#
#             if not valuation_account:
#                 _logger.warning(
#                     "Anglo-Saxon (Delivery): Stock Valuation Account missing on "
#                     "category '%s' — skipping '%s'.", categ.name, product.name,
#                 )
#                 continue
#
#             if not output_account:
#                 _logger.warning(
#                     "Anglo-Saxon (Delivery): Stock Output Account missing on "
#                     "category '%s' — skipping '%s'.", categ.name, product.name,
#                 )
#                 continue
#
#             unit_cost = self._get_unit_cost_delivery(stock_move)
#             qty = stock_move.product_uom_qty
#             value = round(unit_cost * qty, 2)
#
#             if value <= 0.0:
#                 _logger.debug(
#                     "Anglo-Saxon (Delivery): zero value for '%s' — skipping.",
#                     product.name,
#                 )
#                 continue
#
#             desc = _('%(picking)s — %(product)s') % {
#                 'picking': self.name,
#                 'product': product.display_name,
#             }
#
#             _logger.info(
#                 "Anglo-Saxon (Delivery): picking='%s' product='%s' qty=%s "
#                 "unit_cost=%s value=%s  DR=%s  CR=%s",
#                 self.name, product.name, qty, unit_cost, value,
#                 output_account.code, valuation_account.code,
#             )
#
#             line_vals += [
#                 {   # DR Stock Interim Delivered
#                     'name': desc,
#                     'account_id': output_account.id,
#                     'debit': value,
#                     'credit': 0.0,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#                 {   # CR Stock Valuation (inventory decreases)
#                     'name': desc,
#                     'account_id': valuation_account.id,
#                     'debit': 0.0,
#                     'credit': value,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#             ]
#
#         if not line_vals:
#             _logger.info("Anglo-Saxon (Delivery): no lines to post for '%s'.", self.name)
#             return
#
#         journal = self._get_stock_journal()
#         if not journal:
#             _logger.warning(
#                 "Anglo-Saxon (Delivery): No stock journal found for picking '%s'.",
#                 self.name,
#             )
#             return
#
#         entry = self.env['account.move'].sudo().create({
#             'move_type': 'entry',
#             'journal_id': journal.id,
#             'date': self.date_done or fields.Date.context_today(self),
#             'ref': _('Stock Delivery Valuation: %s') % self.name,
#             'line_ids': [(0, 0, v) for v in line_vals],
#             'company_id': self.company_id.id,
#         })
#         entry.sudo().action_post()
#         self.sudo().delivery_journal_entry_ids = [(4, entry.id)]
#         _logger.info(
#             "Anglo-Saxon (Delivery): Created entry '%s' for picking '%s'.",
#             entry.name, self.name,
#         )
#         # Stamp warehouse analytic immediately — at this point the entry is
#         # posted and linked, so all lines exist and can be tagged.
#         analytic = _get_analytic_from_picking(self)
#         if analytic:
#             _stamp_analytic_on_entry(
#                 entry, analytic,
#                 label='delivery_%s' % self.name,
#             )
#
#     # ── CUSTOMER RETURN / REFUND ──────────────────────────────────────────────
#     # DR  Stock Valuation          (226000)  ← value comes back to inventory
#     # CR  Stock Interim (Delivered)(365000)  ← reverses/clears the interim
#     # ─────────────────────────────────────────────────────────────────────────
#     def _create_return_valuation_entry(self):
#         """
#         Create the REVERSED valuation entry for a customer return/refund picking.
#
#         This is the exact opposite of _create_delivery_valuation_entry():
#             Sale:   DR Stock Interim  /  CR Stock Valuation
#             Return: DR Stock Valuation /  CR Stock Interim   ← this method
#
#         Called by:
#           - PosOrder._create_anglo_saxon_pos_entries() for POS refunds
#           - StockPickingPos._action_done() for non-POS returns
#         Uses receipt_journal_entry_ids as the guard/link field so it does
#         not conflict with delivery_journal_entry_ids on the same picking.
#         """
#         self.ensure_one()
#         line_vals = []
#
#         for stock_move in self.move_ids.filtered(lambda m: m.state == 'done'):
#             product = stock_move.product_id
#             categ = product.categ_id
#
#             if not self._is_perpetual(categ):
#                 continue
#
#             valuation_account = getattr(categ, 'property_stock_valuation_account_id', False)
#             output_account = getattr(categ, 'property_stock_account_output_categ_id', False)
#
#             if not valuation_account:
#                 _logger.warning(
#                     "Anglo-Saxon (Return): Stock Valuation Account missing on "
#                     "category '%s' — skipping '%s'.", categ.name, product.name,
#                 )
#                 continue
#
#             if not output_account:
#                 _logger.warning(
#                     "Anglo-Saxon (Return): Stock Output Account missing on "
#                     "category '%s' — skipping '%s'.", categ.name, product.name,
#                 )
#                 continue
#
#             unit_cost = self._get_unit_cost_delivery(stock_move)
#             qty = stock_move.product_uom_qty
#             value = round(unit_cost * qty, 2)
#
#             if value <= 0.0:
#                 _logger.debug(
#                     "Anglo-Saxon (Return): zero value for '%s' — skipping.",
#                     product.name,
#                 )
#                 continue
#
#             desc = _('%(picking)s — %(product)s') % {
#                 'picking': self.name,
#                 'product': product.display_name,
#             }
#
#             _logger.info(
#                 "Anglo-Saxon (Return): picking='%s' product='%s' qty=%s "
#                 "unit_cost=%s value=%s  DR=%s (valuation)  CR=%s (interim)",
#                 self.name, product.name, qty, unit_cost, value,
#                 valuation_account.code, output_account.code,
#             )
#
#             line_vals += [
#                 {   # DR Stock Valuation — inventory value comes BACK
#                     'name': desc,
#                     'account_id': valuation_account.id,
#                     'debit': value,
#                     'credit': 0.0,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#                 {   # CR Stock Interim (Delivered) — reverses/clears interim
#                     'name': desc,
#                     'account_id': output_account.id,
#                     'debit': 0.0,
#                     'credit': value,
#                     'product_id': product.id,
#                     'product_uom_id': stock_move.product_uom.id,
#                     'quantity': qty,
#                 },
#             ]
#
#         if not line_vals:
#             _logger.info("Anglo-Saxon (Return): no lines to post for '%s'.", self.name)
#             return
#
#         journal = self._get_stock_journal()
#         if not journal:
#             _logger.warning(
#                 "Anglo-Saxon (Return): No stock journal found for picking '%s'.",
#                 self.name,
#             )
#             return
#
#         entry = self.env['account.move'].sudo().create({
#             'move_type': 'entry',
#             'journal_id': journal.id,
#             'date': self.date_done or fields.Date.context_today(self),
#             'ref': _('Stock Return Valuation: %s') % self.name,
#             'line_ids': [(0, 0, v) for v in line_vals],
#             'company_id': self.company_id.id,
#         })
#         entry.sudo().action_post()
#         # Store in receipt_journal_entry_ids (used as guard for returns)
#         self.sudo().receipt_journal_entry_ids = [(4, entry.id)]
#         _logger.info(
#             "Anglo-Saxon (Return): Created entry '%s' for picking '%s'.",
#             entry.name, self.name,
#         )
#
#     # ── HELPERS ──────────────────────────────────────────────────────────────
#
#     def _is_perpetual(self, categ):
#         """
#         Return True if category uses perpetual (real-time) valuation.
#
#         Odoo 19 CE stores company_dependent selection fields as JSONB:
#             {"1": "real_time"}   ← company id 1 → value
#         This method handles both the dict form and plain string form.
#         """
#         val = categ.property_valuation
#         if not val:
#             return False
#         if isinstance(val, dict):
#             val_str = next(iter(val.values()), '') if val else ''
#         else:
#             val_str = str(val)
#         return val_str in PERPETUAL_VALUES
#
#     def _get_unit_cost_receipt(self, stock_move):
#         """
#         Cost to use for a purchase receipt line.
#
#         For ALL cost methods (FIFO, AVCO, Standard), use the confirmed PO line
#         price_unit.  This is the actual invoiced cost and must match what is
#         posted to the GRNI / Stock Interim (Received) account so the two sides
#         clear correctly when the vendor bill is validated.
#
#         Why NOT standard_price for AVCO:
#             Odoo updates standard_price to the new running-average BEFORE
#             button_validate returns, so by the time _create_receipt_valuation_entry
#             runs, standard_price already reflects the blended cost of old stock
#             + this receipt — not the cost of this receipt alone.
#             Example: 10 qty @ ₹50 existing, receipt of 10 qty @ ₹55 →
#             standard_price becomes ₹52.5 (blended) → entry posts ₹525 instead
#             of the correct ₹550.
#
#         Fallback chain (if no PO line is linked):
#             1. stock_move.price_unit  (set by Odoo from PO at move creation)
#             2. product.standard_price (last resort — may be blended for AVCO)
#         """
#         po_line = getattr(stock_move, 'purchase_line_id', False)
#         if po_line and po_line.price_unit > 0:
#             return po_line.price_unit
#
#         # Fallback: Odoo copies PO price_unit onto the stock move itself
#         move_price = getattr(stock_move, 'price_unit', 0.0)
#         if move_price and move_price > 0:
#             return move_price
#
#         return stock_move.product_id.standard_price or 0.0
#
#     def _get_unit_cost_delivery(self, stock_move):
#         """
#         Cost to use for a delivery/sales line.
#         Always uses the product's current standard_price (AVCO value).
#         For FIFO this will be the oldest lot cost — standard_price holds it.
#         """
#         return stock_move.product_id.standard_price or 0.0
#
#     def _get_stock_journal(self):
#         """
#         Resolve stock journal in order of preference:
#         1. property_stock_journal from the product category.
#         2. A general journal with 'Stock' in its name for this company.
#         3. Any general journal for this company (last resort).
#         """
#         for move in self.move_ids.filtered(lambda m: m.state == 'done'):
#             journal = getattr(move.product_id.categ_id, 'property_stock_journal', False)
#             if journal:
#                 return journal
#
#         Journal = self.env['account.journal']
#         return (
#             Journal.search([
#                 ('type', '=', 'general'),
#                 ('name', 'ilike', 'Stock'),
#                 ('company_id', '=', self.company_id.id),
#             ], limit=1)
#             or Journal.search([
#                 ('type', '=', 'general'),
#                 ('company_id', '=', self.company_id.id),
#             ], limit=1)
#         )
#
#     # ── Smart buttons ────────────────────────────────────────────────────────
#
#     def action_view_receipt_journal_entries(self):
#         self.ensure_one()
#         return {
#             'type': 'ir.actions.act_window',
#             'name': _('Receipt Journal Entries'),
#             'res_model': 'account.move',
#             'view_mode': 'list,form',
#             'domain': [('id', 'in', self.receipt_journal_entry_ids.ids)],
#             'context': {'default_move_type': 'entry'},
#         }
#
#     def action_view_delivery_journal_entries(self):
#         self.ensure_one()
#         return {
#             'type': 'ir.actions.act_window',
#             'name': _('Delivery Journal Entries'),
#             'res_model': 'account.move',
#             'view_mode': 'list,form',
#             'domain': [('id', 'in', self.delivery_journal_entry_ids.ids)],
#             'context': {'default_move_type': 'entry'},
#         }