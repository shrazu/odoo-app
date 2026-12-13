from odoo import api, fields, models

DELIVERY_SLOTS = [('morning', 'Morning'), ('evening', 'Evening')]
PAYMENT_METHODS = [('cod', 'Cash on delivery'), ('online', 'Online payment')]
APP_STATUSES = [
    ('placed', 'Placed'),
    ('awaiting_payment', 'Awaiting payment'),
    ('confirmed', 'Confirmed'),
    ('out_for_delivery', 'Out for delivery'),
    ('delivered', 'Delivered'),
    ('cancelled', 'Cancelled'),
]


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    shonarga_source = fields.Selection(
        [('app', 'Mobile app'), ('subscription', 'Subscription')],
        string='App Source', copy=False, index=True, readonly=True,
    )
    shonarga_delivery_date = fields.Date(string='Delivery Date (App)', copy=False)
    shonarga_delivery_slot = fields.Selection(DELIVERY_SLOTS, string='Delivery Slot', copy=False)
    shonarga_payment_method = fields.Selection(PAYMENT_METHODS, string='App Payment Method', copy=False)
    shonarga_out_for_delivery = fields.Boolean(string='Out for Delivery', copy=False)
    shonarga_subscription_id = fields.Many2one(
        'shonarga.subscription', string='Milk Subscription', copy=False, index=True, readonly=True,
    )
    shonarga_app_status = fields.Selection(
        APP_STATUSES, string='App Status', compute='_compute_shonarga_app_status',
    )

    @api.depends('state', 'shonarga_payment_method', 'shonarga_out_for_delivery', 'picking_ids.state')
    def _compute_shonarga_app_status(self):
        for order in self:
            order.shonarga_app_status = order._shonarga_status()

    def _shonarga_status(self):
        self.ensure_one()
        if self.state == 'cancel':
            return 'cancelled'
        if self.state in ('draft', 'sent'):
            return 'awaiting_payment' if self.shonarga_payment_method == 'online' else 'placed'
        pickings = self.picking_ids.filtered(lambda p: p.state != 'cancel')
        if pickings and all(p.state == 'done' for p in pickings):
            return 'delivered'
        if self.shonarga_out_for_delivery:
            return 'out_for_delivery'
        return 'confirmed'

    def _shonarga_payment_info(self):
        """Return (payment_status, amount_due) as the customer should see it."""
        self.ensure_one()
        invoices = self.invoice_ids.filtered(
            lambda m: m.state == 'posted' and m.move_type == 'out_invoice')
        if invoices:
            due = sum(invoices.mapped('amount_residual'))
            states = set(invoices.mapped('payment_state'))
            if states <= {'paid', 'in_payment', 'reversed'}:
                return 'paid', due
            if 'partial' in states or states & {'paid', 'in_payment'}:
                return 'partial', due
            return 'unpaid', due
        paid = sum(self.transaction_ids.filtered(
            lambda t: t.state in ('done', 'authorized')).mapped('amount'))
        if paid and self.currency_id.compare_amounts(paid, self.amount_total) >= 0:
            return 'paid', 0.0
        if paid:
            return 'partial', self.amount_total - paid
        return 'unpaid', self.amount_total

    def action_shonarga_out_for_delivery(self):
        self.write({'shonarga_out_for_delivery': True})

    def _shonarga_app_dict(self, with_lines=False):
        self.ensure_one()
        payment_status, amount_due = self._shonarga_payment_info()
        data = {
            'id': self.id,
            'name': self.name,
            'date': fields.Datetime.to_string(self.date_order),
            'delivery_date': fields.Date.to_string(self.shonarga_delivery_date),
            'delivery_slot': self.shonarga_delivery_slot or None,
            'status': self._shonarga_status(),
            'payment_method': self.shonarga_payment_method or None,
            'payment_status': payment_status,
            'amount_total': self.amount_total,
            'amount_due': amount_due,
            'currency': self.currency_id.name,
            'subscription_id': self.shonarga_subscription_id.id or None,
            'payment_url': None,
        }
        if self.state != 'cancel' and payment_status != 'paid' \
                and self.shonarga_payment_method == 'online':
            data['payment_url'] = self.get_base_url() + self.get_portal_url()
        if with_lines:
            data['lines'] = [{
                'product_id': line.product_id.product_tmpl_id.id,
                'name': line.product_id.display_name,
                'quantity': line.product_uom_qty,
                'price_unit': line.price_unit,
                'subtotal': line.price_subtotal,
            } for line in self.order_line.filtered(lambda l: not l.display_type)]
            data['address'] = self.partner_shipping_id._shonarga_address_text()
            data['note'] = self.client_order_ref or None
        return data
