import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

PARAM_PREFIX = 'shonarga_mobile_api.'
BD_MOBILE_RE = re.compile(r'^01[3-9]\d{8}$')


def normalize_bd_phone(phone):
    """Return a Bangladesh mobile number as +8801XXXXXXXXX, or False.

    Accepts 01XXXXXXXXX, 8801XXXXXXXXX and +8801XXXXXXXXX, with spaces or dashes.
    """
    if not phone:
        return False
    digits = re.sub(r'\D', '', str(phone))
    if digits.startswith('880'):
        digits = digits[2:]
    if not BD_MOBILE_RE.match(digits):
        return False
    return '+88' + digits


class ShonargaOtp(models.Model):
    _name = 'shonarga.otp'
    _description = 'Shonarga App Login Code'
    _order = 'id desc'

    phone = fields.Char(required=True, index=True)
    code_hash = fields.Char(required=True)
    expires_at = fields.Datetime(required=True)
    attempts = fields.Integer(default=0)
    used = fields.Boolean(default=False)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    @api.model
    def _param(self, key, default=False):
        return self.env['ir.config_parameter'].sudo().get_param(PARAM_PREFIX + key, default)

    @api.model
    def _int_param(self, key, default):
        try:
            return int(self._param(key, default))
        except (TypeError, ValueError):
            return default

    @api.model
    def _is_debug(self):
        return str(self._param('otp_debug', 'False')).lower() in ('1', 'true', 'yes')

    @api.model
    def _hash_code(self, phone, code):
        secret = self.env['ir.config_parameter'].sudo().get_param('database.secret', '')
        return hmac.new(secret.encode(), f'{phone}:{code}'.encode(), hashlib.sha256).hexdigest()

    # ------------------------------------------------------------------
    # Public API used by the controller
    # ------------------------------------------------------------------
    @api.model
    def request_code(self, phone):
        """Create a new code for ``phone`` (already normalized) and send it.

        Returns a dict for the API response. In debug mode the code itself is
        included so the app can be tested without an SMS provider.
        """
        now = fields.Datetime.now()
        max_per_hour = self._int_param('otp_max_per_hour', 5)
        recent = self.sudo().search_count([
            ('phone', '=', phone),
            ('create_date', '>=', now - timedelta(hours=1)),
        ])
        if recent >= max_per_hour:
            raise UserError(_('Too many code requests. Please try again later.'))

        length = self._int_param('otp_length', 6)
        validity = self._int_param('otp_validity_minutes', 5)
        code = ''.join(secrets.choice('0123456789') for _i in range(length))
        # Older unused codes for this phone stop working.
        self.sudo().search([('phone', '=', phone), ('used', '=', False)]).write({'used': True})
        self.sudo().create({
            'phone': phone,
            'code_hash': self._hash_code(phone, code),
            'expires_at': now + timedelta(minutes=validity),
        })
        sent = self._send_sms(phone, code)
        result = {'expires_in': validity * 60, 'sms_sent': sent}
        if self._is_debug():
            _logger.info('Shonarga OTP (debug mode) for %s: %s', phone, code)
            result['debug_code'] = code
        elif not sent:
            raise UserError(_('Could not send the login code. Please try again later.'))
        return result

    @api.model
    def verify_code(self, phone, code):
        """Return True when ``code`` is the latest valid code for ``phone``."""
        otp = self.sudo().search([('phone', '=', phone), ('used', '=', False)], limit=1)
        if not otp or otp.expires_at < fields.Datetime.now():
            return False
        max_attempts = self._int_param('otp_max_attempts', 5)
        if otp.attempts >= max_attempts:
            otp.used = True
            return False
        if not hmac.compare_digest(otp.code_hash, self._hash_code(phone, str(code or '').strip())):
            otp.attempts += 1
            return False
        otp.used = True
        return True

    # ------------------------------------------------------------------
    # SMS sending
    # ------------------------------------------------------------------
    @api.model
    def _send_sms(self, phone, code):
        """Send the code through a generic HTTP SMS gateway.

        Set the system parameter ``shonarga_mobile_api.sms_gateway_url`` to a URL
        with ``{phone}`` and ``{message}`` placeholders, for example the "send SMS"
        URL that a Bangladeshi SMS provider gives you. Without it nothing is sent.
        Override this method for gateways that need a POST body.
        """
        url_template = self._param('sms_gateway_url')
        if not url_template:
            return False
        message = self._param('sms_message', 'Your Shonarga login code is {code}') \
            .replace('{code}', code)
        local_phone = phone.replace('+', '')
        url = url_template.replace('{phone}', requests.utils.quote(local_phone)) \
            .replace('{message}', requests.utils.quote(message))
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
        except requests.RequestException:
            _logger.exception('Shonarga OTP: SMS gateway call failed for %s', phone)
            return False
        return True

    @api.autovacuum
    def _gc_old_codes(self):
        self.sudo().search([('create_date', '<', fields.Datetime.now() - timedelta(days=2))]).unlink()
