import hashlib
import secrets
from datetime import timedelta

from odoo import api, fields, models


class ShonargaApiToken(models.Model):
    _name = 'shonarga.api.token'
    _description = 'Shonarga App Token'
    _order = 'id desc'

    partner_id = fields.Many2one('res.partner', required=True, ondelete='cascade', index=True)
    token_hash = fields.Char(required=True, index=True)
    expires_at = fields.Datetime(required=True)
    last_used_at = fields.Datetime()
    device_name = fields.Char()
    active = fields.Boolean(default=True)

    @api.model
    def _hash(self, token):
        return hashlib.sha256(token.encode()).hexdigest()

    @api.model
    def issue(self, partner, device_name=None):
        """Create a token for ``partner`` and return the plain token (shown once)."""
        days = self.env['shonarga.otp']._int_param('token_validity_days', 90)
        token = secrets.token_urlsafe(32)
        self.sudo().create({
            'partner_id': partner.id,
            'token_hash': self._hash(token),
            'expires_at': fields.Datetime.now() + timedelta(days=days),
            'device_name': (device_name or '')[:64] or False,
        })
        return token

    @api.model
    def find_partner(self, token):
        """Return the partner for a valid token, or an empty recordset."""
        if not token:
            return self.env['res.partner']
        record = self.sudo().search([('token_hash', '=', self._hash(token))], limit=1)
        now = fields.Datetime.now()
        if not record or record.expires_at < now:
            return self.env['res.partner']
        # Sliding expiry: each use moves the end date to "validity days from now".
        # Written at most once an hour so reads stay cheap.
        if not record.last_used_at or record.last_used_at < now - timedelta(hours=1):
            days = self.env['shonarga.otp']._int_param('token_validity_days', 90)
            record.write({'last_used_at': now, 'expires_at': now + timedelta(days=days)})
        return record.partner_id

    def action_revoke(self):
        """Log the customer out of the app on this device (from Odoo)."""
        self.write({'active': False})

    @api.model
    def revoke(self, token):
        self.sudo().search([('token_hash', '=', self._hash(token))]).write({'active': False})

    @api.autovacuum
    def _gc_expired_tokens(self):
        self.sudo().with_context(active_test=False).search([
            ('expires_at', '<', fields.Datetime.now() - timedelta(days=30)),
        ]).unlink()
