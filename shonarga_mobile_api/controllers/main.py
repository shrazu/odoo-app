"""JSON API used by the Shonarga customer app.

Every route answers JSON. Errors look like ``{"error": {"code": ..., "message": ...}}``
with a matching HTTP status. Routes other than login need the header
``Authorization: Bearer <token>`` that /auth/otp/verify returns.
"""
import base64
import functools
import json
import logging
from datetime import datetime, time, timedelta

import pytz

from odoo import fields, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from ..models.otp import normalize_bd_phone

_logger = logging.getLogger(__name__)

API = '/api/v1'
SLOTS = ('morning', 'evening')
WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')


class ApiError(Exception):
    def __init__(self, message, status=400, code='bad_request'):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _json(data, status=200):
    return request.make_json_response(data, status=status)


def _error(message, status=400, code='bad_request'):
    return _json({'error': {'code': code, 'message': message}}, status=status)


def _body():
    raw = request.httprequest.get_data(as_text=True)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ApiError('The request body is not valid JSON.') from exc
    if not isinstance(data, dict):
        raise ApiError('The request body must be a JSON object.')
    return data


def _token_from_header():
    header = request.httprequest.headers.get('Authorization', '')
    if header.lower().startswith('bearer '):
        return header[7:].strip()
    return None


def api_route(path, methods=('GET',), auth=True):
    """Route decorator: JSON in and out, error handling and token check.

    With ``auth=True`` the wrapped method receives ``partner`` (the logged-in
    customer, as superuser recordset) as its first argument after ``self``.
    """
    def decorator(func):
        @http.route(f'{API}{path}', type='http', auth='public', methods=list(methods),
                    csrf=False, save_session=False)
        @functools.wraps(func)
        def wrapper(self, *args, **kwargs):
            try:
                if auth:
                    partner = request.env['shonarga.api.token'].find_partner(_token_from_header())
                    if not partner:
                        return _error('Please log in again.', 401, 'unauthorized')
                    return func(self, partner.sudo(), *args, **kwargs)
                return func(self, *args, **kwargs)
            except ApiError as exc:
                request.env.cr.rollback()
                return _error(exc.message, exc.status, exc.code)
            except (UserError, ValidationError) as exc:
                request.env.cr.rollback()
                return _error(str(exc.args[0] if exc.args else exc), 400, 'validation_error')
            except Exception:  # noqa: BLE001
                request.env.cr.rollback()
                _logger.exception('Shonarga API error on %s', path)
                return _error('Something went wrong. Please try again.', 500, 'server_error')
        return wrapper
    return decorator


class ShonargaMobileApi(http.Controller):

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _env(self):
        return request.env(su=True)

    def _company(self):
        return self._env().company

    def _param(self, key, default=None):
        return self._env()['ir.config_parameter'].get_param('shonarga_mobile_api.' + key, default)

    def _today(self):
        tz = pytz.timezone(self._company().partner_id.tz or 'Asia/Dhaka')
        return datetime.now(tz).date(), datetime.now(tz).hour

    def _earliest_delivery_date(self):
        """Tomorrow, or the day after if today's order cut-off hour has passed."""
        today, hour = self._today()
        try:
            cutoff = int(self._param('order_cutoff_hour', 20))
        except ValueError:
            cutoff = 20
        return today + timedelta(days=2 if hour >= cutoff else 1)

    def _app_products(self):
        return self._env()['product.template'].search([
            ('shonarga_app_available', '=', True),
            ('sale_ok', '=', True),
            ('company_id', 'in', [False, self._company().id]),
        ], order='shonarga_app_sequence, name')

    def _product_variant(self, template_id):
        try:
            template_id = int(template_id)
        except (TypeError, ValueError) as exc:
            raise ApiError('Unknown product.') from exc
        template = self._app_products().filtered(lambda t: t.id == template_id)
        if not template or not template.product_variant_id:
            raise ApiError('This product is not available.', 404, 'not_found')
        return template.product_variant_id

    def _parse_lines(self, lines):
        if not isinstance(lines, list) or not lines:
            raise ApiError('Add at least one product.')
        parsed = []
        for line in lines:
            if not isinstance(line, dict):
                raise ApiError('Each line needs product_id and quantity.')
            try:
                qty = float(line.get('quantity', 0))
            except (TypeError, ValueError) as exc:
                raise ApiError('Quantity must be a number.') from exc
            if qty <= 0 or qty > 1000:
                raise ApiError('Quantity must be between 1 and 1000.')
            parsed.append((self._product_variant(line.get('product_id')), qty))
        return parsed

    def _parse_date(self, value, field_name):
        if not value:
            return None
        try:
            return fields.Date.to_date(value)
        except (TypeError, ValueError) as exc:
            raise ApiError(f'{field_name} must be a date like 2026-12-31.') from exc

    def _parse_slot(self, value):
        slot = value or 'morning'
        if slot not in SLOTS:
            raise ApiError('Delivery slot must be morning or evening.')
        return slot

    def _shipping_address(self, partner, address_id):
        if not address_id:
            return partner
        try:
            address_id = int(address_id)
        except (TypeError, ValueError) as exc:
            raise ApiError('Unknown address.') from exc
        address = partner.child_ids.filtered(lambda c: c.id == address_id and c.type == 'delivery')
        if not address:
            raise ApiError('Unknown address.', 404, 'not_found')
        return address

    def _own_order(self, partner, order_id):
        order = self._env()['sale.order'].browse(int(order_id)).exists()
        if not order or order.partner_id.commercial_partner_id != partner.commercial_partner_id:
            raise ApiError('Order not found.', 404, 'not_found')
        return order

    def _own_subscription(self, partner, sub_id):
        sub = self._env()['shonarga.subscription'].browse(int(sub_id)).exists()
        if not sub or sub.partner_id != partner:
            raise ApiError('Subscription not found.', 404, 'not_found')
        return sub

    def _product_dict(self, template):
        variant = template.product_variant_id
        base = request.httprequest.host_url.rstrip('/')
        return {
            'id': template.id,
            'name': template.name,
            'description': template.description_sale or None,
            'price': template.list_price,
            'currency': template.currency_id.name,
            'unit': template.uom_id.name,
            'in_stock': (variant.qty_available > 0) if template.is_storable else True,
            'image_url': f'{base}{API}/products/{template.id}/image' if template.image_128 else None,
        }

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------
    @api_route('/auth/otp/request', methods=('POST',), auth=False)
    def otp_request(self):
        phone = normalize_bd_phone(_body().get('phone'))
        if not phone:
            raise ApiError('Enter a valid Bangladesh mobile number, like 01712345678.')
        result = self._env()['shonarga.otp'].request_code(phone)
        return _json({'phone': phone, **result})

    @api_route('/auth/otp/verify', methods=('POST',), auth=False)
    def otp_verify(self):
        body = _body()
        phone = normalize_bd_phone(body.get('phone'))
        if not phone or not body.get('code'):
            raise ApiError('Phone and code are required.')
        env = self._env()
        if not env['shonarga.otp'].verify_code(phone, body['code']):
            raise ApiError('The code is wrong or has expired.', 401, 'invalid_code')
        partner = env['res.partner']._shonarga_find_by_phone(phone)
        is_new = not partner
        if is_new:
            name = (body.get('name') or '').strip() or phone
            partner = env['res.partner'].create({
                'name': name,
                'phone': phone,
                'customer_rank': 1,
                'shonarga_app_customer': True,
                'company_id': False,
            })
        elif not partner.shonarga_app_customer:
            partner.shonarga_app_customer = True
        token = env['shonarga.api.token'].issue(partner, body.get('device_name'))
        return _json({'token': token, 'is_new_customer': is_new,
                      'customer': partner._shonarga_app_dict()})

    @api_route('/auth/logout', methods=('POST',))
    def logout(self, partner):
        self._env()['shonarga.api.token'].revoke(_token_from_header())
        return _json({'ok': True})

    # ------------------------------------------------------------------
    # Settings the app needs
    # ------------------------------------------------------------------
    @api_route('/config', auth=False)
    def config(self):
        company = self._company()
        try:
            min_amount = float(self._param('min_order_amount', 0))
        except ValueError:
            min_amount = 0.0
        return _json({
            'company_name': company.name,
            'currency': company.currency_id.name,
            'delivery_slots': [{'code': 'morning', 'label': 'Morning'},
                               {'code': 'evening', 'label': 'Evening'}],
            'payment_methods': [{'code': 'cod', 'label': 'Cash on delivery'},
                                {'code': 'online', 'label': 'Pay online'}],
            'earliest_delivery_date': fields.Date.to_string(self._earliest_delivery_date()),
            'min_order_amount': min_amount,
            'support_phone': company.phone or None,
        })

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------
    @api_route('/me')
    def me(self, partner):
        return _json(partner._shonarga_app_dict())

    @api_route('/me', methods=('PUT', 'POST'), auth=True)
    def me_update(self, partner):
        body = _body()
        vals = {}
        for key in ('name', 'email', 'street', 'street2', 'city', 'zip'):
            if key in body:
                value = (body[key] or '').strip()
                if key == 'name' and not value:
                    raise ApiError('Name cannot be empty.')
                vals[key] = value or False
        if vals:
            partner.write(vals)
        return _json(partner._shonarga_app_dict())

    @api_route('/me/addresses', methods=('POST',))
    def address_create(self, partner):
        body = _body()
        if not (body.get('street') or '').strip():
            raise ApiError('Street address is required.')
        address = self._env()['res.partner'].create({
            'parent_id': partner.id,
            'type': 'delivery',
            'name': (body.get('label') or '').strip() or False,
            'street': body.get('street'),
            'street2': body.get('street2') or False,
            'city': body.get('city') or False,
            'zip': body.get('zip') or False,
            'phone': partner.phone,
        })
        return _json({**partner._shonarga_app_dict(), 'new_address_id': address.id}, 201)

    @api_route('/me/addresses/<int:address_id>', methods=('DELETE',))
    def address_delete(self, partner, address_id):
        address = self._shipping_address(partner, address_id)
        address.active = False
        return _json(partner._shonarga_app_dict())

    # ------------------------------------------------------------------
    # Products
    # ------------------------------------------------------------------
    @api_route('/products', auth=False)
    def products(self):
        return _json({'products': [self._product_dict(t) for t in self._app_products()]})

    @http.route(f'{API}/products/<int:template_id>/image', type='http', auth='public',
                methods=['GET'], save_session=False)
    def product_image(self, template_id):
        template = self._app_products().filtered(lambda t: t.id == template_id)
        if not template or not template.image_512:
            return request.not_found()
        content = base64.b64decode(template.image_512)
        mimetype = 'image/png' if content[:4] == b'\x89PNG' else 'image/jpeg'
        return request.make_response(content, headers=[
            ('Content-Type', mimetype),
            ('Cache-Control', 'public, max-age=3600'),
        ])

    # ------------------------------------------------------------------
    # One-time orders
    # ------------------------------------------------------------------
    @api_route('/orders')
    def orders(self, partner):
        try:
            limit = min(int(request.params.get('limit', 30)), 100)
            offset = max(int(request.params.get('offset', 0)), 0)
        except ValueError as exc:
            raise ApiError('limit and offset must be numbers.') from exc
        domain = [('partner_id', 'child_of', partner.commercial_partner_id.id),
                  ('shonarga_source', '!=', False)]
        orders = self._env()['sale.order'].search(domain, limit=limit, offset=offset,
                                                  order='date_order desc, id desc')
        total = self._env()['sale.order'].search_count(domain)
        return _json({'orders': [o._shonarga_app_dict() for o in orders], 'total': total})

    @api_route('/orders/<int:order_id>')
    def order_detail(self, partner, order_id):
        return _json(self._own_order(partner, order_id)._shonarga_app_dict(with_lines=True))

    @api_route('/orders', methods=('POST',))
    def order_create(self, partner):
        body = _body()
        lines = self._parse_lines(body.get('lines'))
        delivery_date = self._parse_date(body.get('delivery_date'), 'delivery_date') \
            or self._earliest_delivery_date()
        if delivery_date < self._earliest_delivery_date():
            raise ApiError('This delivery date is too soon. Please pick a later date.')
        payment_method = body.get('payment_method') or 'cod'
        if payment_method not in ('cod', 'online'):
            raise ApiError('Payment method must be cod or online.')
        shipping = self._shipping_address(partner, body.get('address_id'))
        if not (shipping.street or shipping.city):
            raise ApiError('Please add your delivery address first.', 400, 'address_required')
        order = self._env()['sale.order'].create({
            'partner_id': partner.id,
            'partner_shipping_id': shipping.id,
            'shonarga_source': 'app',
            'shonarga_delivery_date': delivery_date,
            'shonarga_delivery_slot': self._parse_slot(body.get('delivery_slot')),
            'shonarga_payment_method': payment_method,
            'client_order_ref': (body.get('note') or '').strip()[:200] or False,
            'require_payment': payment_method == 'online',
            'order_line': [(0, 0, {'product_id': p.id, 'product_uom_qty': q}) for p, q in lines],
        })
        try:
            min_amount = float(self._param('min_order_amount', 0))
        except ValueError:
            min_amount = 0.0
        if order.amount_total < min_amount:
            raise ApiError(f'The minimum order is {min_amount:g} {order.currency_id.name}.')
        if payment_method == 'cod':
            order.action_confirm()
        # Online orders stay quotations; Odoo confirms them when the payment succeeds.
        return _json(order._shonarga_app_dict(with_lines=True), 201)

    @api_route('/orders/<int:order_id>/cancel', methods=('POST',))
    def order_cancel(self, partner, order_id):
        order = self._own_order(partner, order_id)
        if order._shonarga_status() not in ('placed', 'awaiting_payment', 'confirmed') \
                or order._shonarga_payment_info()[0] != 'unpaid':
            raise ApiError('This order can no longer be cancelled from the app. Please call us.')
        order._action_cancel()
        return _json(order._shonarga_app_dict(with_lines=True))

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------
    @api_route('/subscriptions')
    def subscriptions(self, partner):
        subs = self._env()['shonarga.subscription'].search(
            [('partner_id', '=', partner.id), ('state', '!=', 'cancelled')])
        return _json({'subscriptions': [s._shonarga_app_dict() for s in subs]})

    @api_route('/subscriptions', methods=('POST',))
    def subscription_create(self, partner):
        body = _body()
        lines = self._parse_lines(body.get('lines'))
        frequency = body.get('frequency') or 'daily'
        if frequency not in ('daily', 'weekly'):
            raise ApiError('Frequency must be daily or weekly.')
        weekdays = body.get('weekdays') or []
        if frequency == 'weekly' and (not isinstance(weekdays, list)
                                      or not set(weekdays) <= set(WEEKDAYS) or not weekdays):
            raise ApiError('Choose at least one weekday (mon to sun).')
        start = self._parse_date(body.get('start_date'), 'start_date') or self._earliest_delivery_date()
        if start < self._earliest_delivery_date():
            raise ApiError('The start date is too soon. Please pick a later date.')
        shipping = self._shipping_address(partner, body.get('address_id'))
        if not (shipping.street or shipping.city):
            raise ApiError('Please add your delivery address first.', 400, 'address_required')
        vals = {
            'partner_id': partner.id,
            'partner_shipping_id': shipping.id,
            'frequency': frequency,
            'delivery_slot': self._parse_slot(body.get('delivery_slot')),
            'start_date': start,
            'note': (body.get('note') or '').strip()[:500] or False,
            'line_ids': [(0, 0, {'product_id': p.id, 'quantity': q}) for p, q in lines],
        }
        if frequency == 'weekly':
            vals.update({day: day in weekdays for day in WEEKDAYS})
        sub = self._env()['shonarga.subscription'].create(vals)
        return _json(sub._shonarga_app_dict(), 201)

    @api_route('/subscriptions/<int:sub_id>/pause', methods=('POST',))
    def subscription_pause(self, partner, sub_id):
        sub = self._own_subscription(partner, sub_id)
        until = self._parse_date(_body().get('until'), 'until')
        if until and until < self._today()[0]:
            raise ApiError('The pause end date is in the past.')
        sub.action_pause(until)
        return _json(sub._shonarga_app_dict())

    @api_route('/subscriptions/<int:sub_id>/resume', methods=('POST',))
    def subscription_resume(self, partner, sub_id):
        sub = self._own_subscription(partner, sub_id)
        sub.action_resume()
        return _json(sub._shonarga_app_dict())

    @api_route('/subscriptions/<int:sub_id>/skip', methods=('POST',))
    def subscription_skip(self, partner, sub_id):
        sub = self._own_subscription(partner, sub_id)
        day = self._parse_date(_body().get('date'), 'date')
        if not day:
            raise ApiError('date is required.')
        if day < self._earliest_delivery_date():
            raise ApiError('It is too late to skip this day. Please call us.')
        sub.action_skip(day)
        return _json(sub._shonarga_app_dict())

    @api_route('/subscriptions/<int:sub_id>/cancel', methods=('POST',))
    def subscription_cancel(self, partner, sub_id):
        sub = self._own_subscription(partner, sub_id)
        sub.action_cancel()
        return _json(sub._shonarga_app_dict())

    # ------------------------------------------------------------------
    # Invoices and dues
    # ------------------------------------------------------------------
    @api_route('/invoices')
    def invoices(self, partner):
        moves = self._env()['account.move'].search([
            ('partner_id', 'child_of', partner.commercial_partner_id.id),
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
        ], order='invoice_date desc, id desc', limit=100)
        base = moves[:1].get_base_url() if moves else ''
        invoices = [{
            'id': m.id,
            'name': m.name,
            'date': fields.Date.to_string(m.invoice_date),
            'due_date': fields.Date.to_string(m.invoice_date_due),
            'amount_total': m.amount_total,
            'amount_due': m.amount_residual,
            'payment_state': m.payment_state,
            'currency': m.currency_id.name,
            'payment_url': base + m.get_portal_url() if m.amount_residual > 0 else None,
        } for m in moves]
        unpaid_orders = self._env()['sale.order'].search([
            ('partner_id', 'child_of', partner.commercial_partner_id.id),
            ('shonarga_source', '!=', False),
            ('state', '=', 'sale'),
            ('invoice_ids', '=', False),
        ])
        uninvoiced_due = sum(o._shonarga_payment_info()[1] for o in unpaid_orders)
        invoice_due = sum(m.amount_residual for m in moves)
        return _json({
            'invoices': invoices,
            'total_due': invoice_due + uninvoiced_due,
            'invoice_due': invoice_due,
            'uninvoiced_due': uninvoiced_due,
            'currency': self._company().currency_id.name,
        })
