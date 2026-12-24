# -*- coding: utf-8 -*-
"""
pos_stock_picking.py  (v10 - simplified, kind-based)

All entry logic lives in stock_picking.py and is driven by the picking's
location usage, so a POS refund (customer -> internal) is automatically a
'sale_return' and a POS sale (internal -> customer) a 'delivery'. No more
"create a wrong entry, then delete it" workaround.

Who creates the entry:

  * NON-POS pickings  -> stock.picking._action_done  (this file)
  * POS pickings      -> pos.order._process_saved_order (full order context,
                         pos_order_id already set)  +  pos.session
                         ._validate_session safety net (catches anything the
                         order hook missed, e.g. pickings created at session
                         closing)

POS pickings are recognised by '/POS/' in the name or by pos_order_id. They
are skipped in _action_done because at that moment pos_order_id is not yet
set and the POS hooks below will handle them.

Every path is idempotent: stock_picking.py checks the guard field
(receipt / delivery / return journal entries) before creating anything.
"""
import logging
from odoo import models

_logger = logging.getLogger(__name__)


# ── Non-POS pickings ─────────────────────────────────────────────────────────
class StockPickingPos(models.Model):
    _inherit = 'stock.picking'

    def _is_pos_picking(self):
        """
        True for POS pickings. The name is set before pos_order_id is, so the
        name pattern is checked first (e.g. KDTY/POS/00059).
        """
        self.ensure_one()
        if '/POS/' in (self.name or ''):
            return True
        return bool('pos_order_id' in self._fields and self.pos_order_id)

    def _action_done(self):
        """
        Fires for every validation path (button, immediate-transfer wizard,
        backorder wizard, scheduler, API). Creates the valuation entry for
        receipt / delivery / sale return / purchase return.
        """
        res = super()._action_done()

        for picking in self.filtered(lambda p: p.state == 'done'):
            if picking._is_pos_picking():
                _logger.debug(
                    "Anglo-Saxon _action_done: skip POS picking '%s' "
                    "(handled by POS hooks).", picking.name,
                )
                continue
            picking._try_create_anglo_saxon_entry()

        return res


# ── POS orders ───────────────────────────────────────────────────────────────
class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _process_saved_order(self, draft):
        """Runs after _create_order_picking(): picking exists and is done."""
        res = super()._process_saved_order(draft)
        if not draft:
            self._create_anglo_saxon_pos_valuation_entries()
        return res

    def _create_anglo_saxon_pos_valuation_entries(self):
        """
        Create the valuation entry for every done picking of the order.
        The picking decides sale vs refund by its own locations, and the guard
        in _create_anglo_saxon_entry() makes repeated calls harmless.
        """
        for order in self:
            for picking in order.picking_ids.filtered(lambda p: p.state == 'done'):
                picking._try_create_anglo_saxon_entry()


# ── POS sessions (safety net) ────────────────────────────────────────────────
class PosSession(models.Model):
    _inherit = 'pos.session'

    def _validate_session(self, *args, **kwargs):
        """
        After the session is closed, make sure every done picking of its orders
        has its valuation entry. Anything already posted is skipped by the guard.
        """
        res = super()._validate_session(*args, **kwargs)
        for session in self:
            if session.state == 'closed':
                session.order_ids._create_anglo_saxon_pos_valuation_entries()
                # pickings made at session closing are linked to the session only
                for picking in session.picking_ids.filtered(
                        lambda p: p.state == 'done'):
                    picking._try_create_anglo_saxon_entry()
        return res

# the above code is added for sales return and purchase return receipts/deliveries entry perfecting

# # -*- coding: utf-8 -*-
# """
# pos_stock_picking.py  (v4 — definitive fix)
#
# ROOT CAUSE (confirmed from logs v3):
#     _action_done fires for KDTY/POS/00059 BEFORE _process_saved_order.
#     At that moment pos_order_id is NOT yet set on the picking.
#     Origin check also failed — origin was not yet set or didn't match.
#     Result: _action_done created a WRONG sale entry (STJ/0003) for the
#     return picking, then _process_saved_order created the CORRECT return
#     entry (STJ/0004) — giving 3 total entries instead of 2.
#
# THE FIX (v4):
#     Detect POS pickings in _action_done by their NAME pattern:
#         POS pickings are always named like 'KDTY/POS/00059', 'WH/OUT/00012'
#         where they contain '/POS/' in the name.
#     This is reliable even before pos_order_id is set.
#
#     Skip ALL pickings whose name contains '/POS/' in _action_done.
#     Let _process_saved_order handle them with full order context.
#
#     _process_saved_order uses receipt_journal_entry_ids as guard for
#     returns so even if _action_done slips through, the return entry
#     won't be duplicated.
#
# ENTRY DIRECTIONS:
#     SALE:   DR 365000 Stock Interim (Delivered)  /  CR 226000 Stock Valuation
#     RETURN: DR 226000 Stock Valuation             /  CR 365000 Stock Interim
# """
# import logging
# from odoo import models
#
# _logger = logging.getLogger(__name__)
#
#
# def _get_analytic_from_picking(picking):
#     if not picking:
#         return False
#     picking_type = picking.picking_type_id
#     if picking_type:
#         wh = getattr(picking_type, 'warehouse_id', False)
#         if wh and getattr(wh, 'analytic_account_id', False):
#             return wh.analytic_account_id
#     src = picking.location_id
#     if src:
#         warehouses = picking.env['stock.warehouse'].search([
#             ('analytic_account_id', '!=', False),
#             ('company_id', '=', picking.company_id.id),
#         ])
#         for wh in warehouses:
#             if src.id == wh.lot_stock_id.id or src._child_of(wh.view_location_id):
#                 return wh.analytic_account_id
#     _logger.warning("POS analytic: no analytic found for picking[%s]", picking.name)
#     return False
#
#
# def _apply_analytic_to_move(move, analytic, label=''):
#     if not move or not analytic:
#         return
#     key = str(analytic.id)
#     for line in move.line_ids.filtered(lambda l: l.account_id):
#         existing = line.analytic_distribution or {}
#         if key not in existing:
#             try:
#                 line.sudo().with_context(
#                     check_move_validity=False,
#                     skip_account_move_synchronization=True,
#                 ).analytic_distribution = {**existing, key: 100.0}
#             except Exception:
#                 _logger.warning("Could not apply analytic to %s line %s", label, line.id, exc_info=True)
#
#
# def _is_pos_picking(picking):
#     """
#     Detect if a picking belongs to POS by its name pattern.
#     POS pickings are always named with '/POS/' in the name:
#         e.g. KDTY/POS/00059, WH/POS/00001
#     This check is reliable even before pos_order_id is set on the picking.
#     """
#     return '/POS/' in (picking.name or '')
#
#
# def _is_pos_refund_order(order):
#     """
#     Detect if a pos.order is a REFUND/RETURN order.
#     Uses 4 detection strategies in order of reliability.
#     """
#     if not order:
#         return False
#
#     # 1. Explicit is_return_order flag (Odoo 17+)
#     if getattr(order, 'is_return_order', False):
#         _logger.info("POS refund detected (is_return_order): order '%s'", order.name)
#         return True
#
#     # 2. refunded_order_ids — this order refunds another order
#     if getattr(order, 'refunded_order_ids', False) and order.refunded_order_ids:
#         _logger.info("POS refund detected (refunded_order_ids): order '%s'", order.name)
#         return True
#
#     # 3. Name or pos_reference contains 'REFUND'
#     order_name = (order.name or '').upper()
#     pos_ref = (getattr(order, 'pos_reference', '') or '').upper()
#     if 'REFUND' in order_name or 'REFUND' in pos_ref:
#         _logger.info("POS refund detected (name/ref): order '%s'", order.name)
#         return True
#
#     # 4. All lines have qty <= 0 and at least one < 0
#     lines = getattr(order, 'lines', [])
#     if lines and all(l.qty <= 0 for l in lines) and any(l.qty < 0 for l in lines):
#         _logger.info("POS refund detected (negative qtys): order '%s'", order.name)
#         return True
#
#     return False
#
#
# class PosOrder(models.Model):
#     _inherit = 'pos.order'
#
#     def _process_saved_order(self, draft):
#         """
#         Hook AFTER _create_order_picking(). At this point:
#         - The picking exists and is done
#         - We have full POS order context to detect refunds
#         """
#         res = super()._process_saved_order(draft)
#         if not draft:
#             self._create_anglo_saxon_pos_valuation_entries()
#         return res
#
#     def _create_anglo_saxon_pos_valuation_entries(self):
#         """
#         Route each done POS picking to correct valuation method.
#         Uses guards to prevent double-posting if _action_done already ran.
#
#         SALE guard:   delivery_journal_entry_ids  (must be empty to proceed)
#         RETURN guard: receipt_journal_entry_ids   (must be empty to proceed)
#         """
#         for order in self:
#             is_refund = _is_pos_refund_order(order)
#
#             eligible = order.picking_ids.filtered(
#                 lambda p: p.state == 'done' and p.picking_type_code == 'outgoing'
#             )
#             if not eligible:
#                 continue
#
#             for picking in eligible:
#                 picking_sudo = picking.sudo()
#
#                 if is_refund:
#                     # RETURN: DR Stock Valuation / CR Stock Interim
#                     if picking_sudo.receipt_journal_entry_ids:
#                         _logger.debug(
#                             "Anglo-Saxon POS return: already posted for '%s' — skip.",
#                             picking.name,
#                         )
#                         continue
#                     # Also reverse any wrong sale entry created by _action_done
#                     if picking_sudo.delivery_journal_entry_ids:
#                         _logger.warning(
#                             "Anglo-Saxon POS return: picking '%s' has a WRONG sale "
#                             "entry from _action_done — reversing it now.",
#                             picking.name,
#                         )
#                         for wrong_entry in picking_sudo.delivery_journal_entry_ids:
#                             try:
#                                 wrong_entry.sudo().button_cancel()
#                                 wrong_entry.sudo().button_draft()
#                                 wrong_entry.sudo().unlink()
#                                 _logger.info(
#                                     "Anglo-Saxon POS: deleted wrong sale entry for "
#                                     "return picking '%s'.", picking.name,
#                                 )
#                             except Exception:
#                                 _logger.error(
#                                     "Anglo-Saxon POS: could not delete wrong entry "
#                                     "for picking '%s'.", picking.name, exc_info=True,
#                                 )
#                         picking_sudo.delivery_journal_entry_ids = [(5,)]
#                     try:
#                         picking._create_return_valuation_entry()
#                         analytic = _get_analytic_from_picking(picking)
#                         if analytic:
#                             for entry in picking_sudo.receipt_journal_entry_ids:
#                                 _apply_analytic_to_move(entry, analytic, label='pos_return_%s' % picking.name)
#                         _logger.info(
#                             "Anglo-Saxon POS: RETURN valuation created for "
#                             "picking '%s' (order '%s')", picking.name, order.name,
#                         )
#                     except Exception:
#                         _logger.error(
#                             "Anglo-Saxon POS: RETURN failed for picking '%s' (order '%s')",
#                             picking.name, order.name, exc_info=True,
#                         )
#
#                 else:
#                     # SALE: DR Stock Interim / CR Stock Valuation
#                     if picking_sudo.delivery_journal_entry_ids:
#                         _logger.debug(
#                             "Anglo-Saxon POS sale: already posted for '%s' — skip.",
#                             picking.name,
#                         )
#                         continue
#                     try:
#                         picking._create_delivery_valuation_entry()
#                         analytic = _get_analytic_from_picking(picking)
#                         if analytic:
#                             for entry in picking_sudo.delivery_journal_entry_ids:
#                                 _apply_analytic_to_move(entry, analytic, label='pos_delivery_%s' % picking.name)
#                         _logger.info(
#                             "Anglo-Saxon POS: SALE valuation created for "
#                             "picking '%s' (order '%s')", picking.name, order.name,
#                         )
#                     except Exception:
#                         _logger.error(
#                             "Anglo-Saxon POS: SALE failed for picking '%s' (order '%s')",
#                             picking.name, order.name, exc_info=True,
#                         )
#
#
# class StockPickingPos(models.Model):
#     _inherit = 'stock.picking'
#
#     def _action_done(self):
#         """
#         Fallback for NON-POS outgoing pickings only.
#
#         CRITICAL (v4): Skip ALL POS pickings detected by name pattern '/POS/'.
#         This is the ONLY reliable check at _action_done time because:
#           - pos_order_id is NOT yet set (set later by _create_order_picking)
#           - origin may not yet be set or may not match
#           - BUT the picking name is always set and always contains '/POS/'
#             for POS pickings (e.g. KDTY/POS/00059)
#
#         POS pickings are fully handled by _process_saved_order which runs
#         after _action_done with full order context.
#         """
#         res = super()._action_done()
#
#         for picking in self:
#             if picking.state != 'done':
#                 continue
#             if picking.picking_type_code != 'outgoing':
#                 continue
#
#             # CRITICAL: Skip POS pickings by name pattern
#             if _is_pos_picking(picking):
#                 _logger.debug(
#                     "Anglo-Saxon _action_done: SKIP POS picking '%s' "
#                     "(name contains /POS/) → handled by _process_saved_order.",
#                     picking.name,
#                 )
#                 continue
#
#             picking_sudo = picking.sudo()
#
#             # Non-POS outgoing delivery
#             if picking_sudo.delivery_journal_entry_ids:
#                 analytic = _get_analytic_from_picking(picking)
#                 if analytic:
#                     for entry in picking_sudo.delivery_journal_entry_ids:
#                         _apply_analytic_to_move(entry, analytic, label='existing_%s' % picking.name)
#                 continue
#
#             try:
#                 picking._create_delivery_valuation_entry()
#                 analytic = _get_analytic_from_picking(picking)
#                 if analytic:
#                     for entry in picking_sudo.delivery_journal_entry_ids:
#                         _apply_analytic_to_move(entry, analytic, label='action_done_%s' % picking.name)
#                 _logger.info(
#                     "Anglo-Saxon _action_done: SALE valuation created for "
#                     "non-POS picking '%s'", picking.name,
#                 )
#             except Exception:
#                 _logger.error(
#                     "Anglo-Saxon _action_done: failed for '%s'",
#                     picking.name, exc_info=True,
#                 )
#
#         return res