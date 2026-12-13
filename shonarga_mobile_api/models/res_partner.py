from odoo import fields, models

from .otp import normalize_bd_phone


class ResPartner(models.Model):
    _inherit = 'res.partner'

    shonarga_app_customer = fields.Boolean(string='App Customer', copy=False)
    shonarga_token_ids = fields.One2many('shonarga.api.token', 'partner_id', string='App Tokens')
    shonarga_token_count = fields.Integer(compute='_compute_shonarga_token_count')
    shonarga_subscription_ids = fields.One2many(
        'shonarga.subscription', 'partner_id', string='Milk Subscriptions')

    def _compute_shonarga_token_count(self):
        counts = dict(self.env['shonarga.api.token'].sudo()._read_group(
            [('partner_id', 'in', self.ids)], ['partner_id'], ['__count']))
        for partner in self:
            partner.shonarga_token_count = counts.get(partner, 0)

    def action_shonarga_view_app_logins(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'shonarga_mobile_api.action_shonarga_api_token')
        action['domain'] = [('partner_id', '=', self.id), ('active', 'in', [True, False])]
        return action

    def action_shonarga_revoke_app_logins(self):
        """Log the customer out of the app on every device."""
        self.env['shonarga.api.token'].sudo().search([('partner_id', 'in', self.ids)]).action_revoke()

    def _shonarga_find_by_phone(self, phone):
        """Find the customer whose phone matches ``phone`` (normalized +8801...)."""
        local = phone[3:] if phone.startswith('+88') else phone
        candidates = self.sudo().search([
            ('phone', 'like', local[-10:]), ('parent_id', '=', False),
        ], order='shonarga_app_customer desc, id')
        for partner in candidates:
            if normalize_bd_phone(partner.phone) == phone:
                return partner
        return self.browse()

    def _shonarga_address_text(self):
        self.ensure_one()
        parts = [self.street, self.street2, self.city, self.zip]
        return ', '.join(p for p in parts if p) or None

    def _shonarga_app_dict(self):
        self.ensure_one()
        addresses = self.child_ids.filtered(lambda c: c.type == 'delivery')
        return {
            'id': self.id,
            'name': self.name,
            # False for a new customer: the app then shows the profile form
            # (name, address, area) before the home screen.
            'profile_complete': bool(self.name and self.name != self.phone and self.street),
            'phone': self.phone,
            'email': self.email or None,
            'street': self.street or None,
            'street2': self.street2 or None,
            'city': self.city or None,
            'zip': self.zip or None,
            'addresses': [{
                'id': a.id,
                'label': a.name or None,
                'street': a.street or None,
                'street2': a.street2 or None,
                'city': a.city or None,
                'zip': a.zip or None,
                'text': a._shonarga_address_text(),
            } for a in addresses],
        }
