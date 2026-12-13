import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .sale_order import DELIVERY_SLOTS

_logger = logging.getLogger(__name__)

WEEKDAY_FIELDS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']


class ShonargaSubscription(models.Model):
    """A standing milk order: the same products delivered every day, or on
    chosen weekdays. A daily scheduled action creates one confirmed Sales order
    per delivery day, so delivery, invoicing and stock stay standard Odoo."""

    _name = 'shonarga.subscription'
    _description = 'Milk Subscription'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(required=True, readonly=True, copy=False, default=lambda s: _('New'))
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, tracking=True,
                                 index=True)
    partner_shipping_id = fields.Many2one(
        'res.partner', string='Delivery Address',
        domain="['|', ('id', '=', partner_id), ('parent_id', '=', partner_id)]")
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    line_ids = fields.One2many('shonarga.subscription.line', 'subscription_id', string='Products',
                               copy=True)
    frequency = fields.Selection(
        [('daily', 'Every day'), ('weekly', 'Chosen weekdays')],
        required=True, default='daily', tracking=True)
    mon = fields.Boolean('Mon')
    tue = fields.Boolean('Tue')
    wed = fields.Boolean('Wed')
    thu = fields.Boolean('Thu')
    fri = fields.Boolean('Fri')
    sat = fields.Boolean('Sat')
    sun = fields.Boolean('Sun')
    delivery_slot = fields.Selection(DELIVERY_SLOTS, required=True, default='morning')
    start_date = fields.Date(required=True, default=lambda s: fields.Date.context_today(s) + timedelta(days=1))
    state = fields.Selection(
        [('active', 'Active'), ('paused', 'Paused'), ('cancelled', 'Cancelled')],
        required=True, default='active', tracking=True)
    pause_until = fields.Date(help='Deliveries restart the day after this date. Empty: paused '
                                   'until resumed by hand.', tracking=True)
    skip_ids = fields.One2many('shonarga.subscription.skip', 'subscription_id', string='Skipped Days')
    order_ids = fields.One2many('sale.order', 'shonarga_subscription_id', string='Orders')
    order_count = fields.Integer(compute='_compute_order_count')
    amount_per_delivery = fields.Monetary(compute='_compute_amount_per_delivery')
    note = fields.Text()

    @api.depends('order_ids')
    def _compute_order_count(self):
        for sub in self:
            sub.order_count = len(sub.order_ids)

    @api.depends('line_ids.subtotal')
    def _compute_amount_per_delivery(self):
        for sub in self:
            sub.amount_per_delivery = sum(sub.line_ids.mapped('subtotal'))

    @api.constrains('frequency', *WEEKDAY_FIELDS)
    def _check_weekdays(self):
        for sub in self:
            if sub.frequency == 'weekly' and not any(sub[f] for f in WEEKDAY_FIELDS):
                raise ValidationError(_('Choose at least one weekday for %s.', sub.name))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('shonarga.subscription') or _('New')
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_pause(self, until=None):
        self.write({'state': 'paused', 'pause_until': until or False})

    def action_resume(self):
        self.write({'state': 'active', 'pause_until': False})

    def action_cancel(self):
        self.write({'state': 'cancelled'})

    def action_skip(self, day):
        day = fields.Date.to_date(day)
        for sub in self:
            if day < fields.Date.context_today(sub):
                raise UserError(_('You cannot skip a day in the past.'))
            if day not in sub.skip_ids.mapped('date'):
                sub.skip_ids = [(0, 0, {'date': day})]
            # If tomorrow's order was already made, cancel it while it is still a draft
            # or not yet out for delivery.
            orders = sub.order_ids.filtered(
                lambda o: o.shonarga_delivery_date == day and o.state != 'cancel'
                and not o.shonarga_out_for_delivery
                and not o.picking_ids.filtered(lambda p: p.state == 'done'))
            for order in orders:
                order._action_cancel()

    def action_view_orders(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Orders'),
            'res_model': 'sale.order',
            'view_mode': 'list,form',
            'domain': [('shonarga_subscription_id', '=', self.id)],
        }

    # ------------------------------------------------------------------
    # Order generation
    # ------------------------------------------------------------------
    def _delivers_on(self, day):
        self.ensure_one()
        if self.state != 'active' or day < self.start_date:
            return False
        if day in self.skip_ids.mapped('date'):
            return False
        if self.frequency == 'weekly':
            return bool(self[WEEKDAY_FIELDS[day.weekday()]])
        return True

    def _prepare_order_vals(self, day):
        self.ensure_one()
        return {
            'partner_id': self.partner_id.id,
            'partner_shipping_id': (self.partner_shipping_id or self.partner_id).id,
            'company_id': self.company_id.id,
            'shonarga_source': 'subscription',
            'shonarga_subscription_id': self.id,
            'shonarga_delivery_date': day,
            'shonarga_delivery_slot': self.delivery_slot,
            'shonarga_payment_method': 'cod',
            'client_order_ref': self.name,
            'order_line': [(0, 0, {
                'product_id': line.product_id.id,
                'product_uom_qty': line.quantity,
            }) for line in self.line_ids],
        }

    def _generate_order_for(self, day):
        """Create and confirm the order for ``day`` if one is due and not made yet."""
        self.ensure_one()
        if not self.line_ids or not self._delivers_on(day):
            return self.env['sale.order']
        existing = self.order_ids.filtered(lambda o: o.shonarga_delivery_date == day)
        if existing:
            return self.env['sale.order']
        order = self.env['sale.order'].with_company(self.company_id).create(
            self._prepare_order_vals(day))
        order.action_confirm()
        return order

    @api.model
    def _cron_generate_orders(self):
        """Daily: restart paused subscriptions whose pause has ended, then make
        the orders for the next delivery day (lead time in days is a setting)."""
        today = fields.Date.context_today(self)
        lead_days = self.env['shonarga.otp']._int_param('subscription_lead_days', 1)
        target = today + timedelta(days=lead_days)
        self.search([('state', '=', 'paused'), ('pause_until', '!=', False),
                     ('pause_until', '<', target)]).action_resume()
        for sub in self.search([('state', '=', 'active')]):
            try:
                with self.env.cr.savepoint():
                    sub._generate_order_for(target)
            except Exception:  # noqa: BLE001 - one bad subscription must not stop the others
                _logger.exception('Shonarga: could not create the order for %s', sub.name)

    def _shonarga_app_dict(self):
        self.ensure_one()
        today = fields.Date.context_today(self)
        next_day = None
        for offset in range(0, 15):
            day = today + timedelta(days=offset)
            if self._delivers_on(day):
                next_day = fields.Date.to_string(day)
                break
        return {
            'id': self.id,
            'name': self.name,
            'state': self.state,
            'frequency': self.frequency,
            'weekdays': [f for f in WEEKDAY_FIELDS if self[f]],
            'delivery_slot': self.delivery_slot,
            'start_date': fields.Date.to_string(self.start_date),
            'pause_until': fields.Date.to_string(self.pause_until) if self.pause_until else None,
            'skipped_dates': [fields.Date.to_string(d) for d in
                              sorted(self.skip_ids.mapped('date')) if d >= today],
            'next_delivery_date': next_day,
            'amount_per_delivery': self.amount_per_delivery,
            'currency': self.currency_id.name,
            'address': (self.partner_shipping_id or self.partner_id)._shonarga_address_text(),
            'lines': [{
                'product_id': line.product_id.product_tmpl_id.id,
                'name': line.product_id.display_name,
                'quantity': line.quantity,
                'price_unit': line.price_unit,
                'subtotal': line.subtotal,
            } for line in self.line_ids],
        }


class ShonargaSubscriptionLine(models.Model):
    _name = 'shonarga.subscription.line'
    _description = 'Milk Subscription Line'

    subscription_id = fields.Many2one('shonarga.subscription', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', required=True,
                                 domain=[('sale_ok', '=', True)])
    quantity = fields.Float(required=True, default=1.0, digits='Product Unit')
    currency_id = fields.Many2one(related='subscription_id.currency_id')
    price_unit = fields.Float(related='product_id.lst_price', string='Unit Price', digits='Product Price')
    subtotal = fields.Monetary(compute='_compute_subtotal')

    @api.depends('quantity', 'price_unit')
    def _compute_subtotal(self):
        for line in self:
            line.subtotal = line.quantity * line.price_unit

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError(_('Quantity must be more than zero.'))


class ShonargaSubscriptionSkip(models.Model):
    _name = 'shonarga.subscription.skip'
    _description = 'Skipped Delivery Day'
    _order = 'date'

    subscription_id = fields.Many2one('shonarga.subscription', required=True, ondelete='cascade')
    date = fields.Date(required=True)
