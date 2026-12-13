import json
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestShonargaApi(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().set_param('shonarga_mobile_api.otp_debug', 'True')
        cls.env['ir.config_parameter'].sudo().set_param('shonarga_mobile_api.order_cutoff_hour', '24')
        cls.milk = cls.env['product.template'].create({
            'name': 'Pasteurized Milk 1 L',
            'list_price': 90.0,
            'sale_ok': True,
            'shonarga_app_available': True,
            'taxes_id': [(5, 0, 0)],
        })
        cls.hidden = cls.env['product.template'].create({
            'name': 'Not in app', 'list_price': 10.0, 'sale_ok': True,
        })

    # helpers -----------------------------------------------------------
    def _call(self, path, body=None, token=None, method=None):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        url = f'/api/v1{path}'
        if method:
            res = self.opener.request(method, self.base_url() + url,
                                      data=json.dumps(body or {}), headers=headers, timeout=30)
        elif body is None:
            res = self.url_open(url, headers=headers)
        else:
            res = self.url_open(url, data=json.dumps(body), headers=headers)
        return res.status_code, res.json()

    def _login(self, phone='01712345678', name=None):
        status, data = self._call('/auth/otp/request', {'phone': phone})
        self.assertEqual(status, 200, data)
        body = {'phone': phone, 'code': data['debug_code']}
        if name:
            body['name'] = name
        status, data = self._call('/auth/otp/verify', body)
        self.assertEqual(status, 200, data)
        return data

    # tests -------------------------------------------------------------
    def test_login_new_and_returning_customer(self):
        status, data = self._call('/auth/otp/request', {'phone': '12345'})
        self.assertEqual(status, 400)

        first = self._login()
        self.assertTrue(first['is_new_customer'])
        self.assertFalse(first['customer']['profile_complete'])
        self.assertEqual(first['customer']['phone'], '+8801712345678')

        # Fill in the profile form.
        status, me = self._call('/me', {'name': 'Rahim', 'street': 'House 5, Road 2',
                                        'street2': 'Mirpur 10', 'city': 'Dhaka'},
                                token=first['token'])
        self.assertEqual(status, 200, me)
        self.assertTrue(me['profile_complete'])

        # Same number written another way finds the same customer.
        second = self._login('+880 1712-345678')
        self.assertFalse(second['is_new_customer'])
        self.assertTrue(second['customer']['profile_complete'])
        self.assertEqual(second['customer']['id'], first['customer']['id'])

    def test_wrong_code_and_bad_token(self):
        self._call('/auth/otp/request', {'phone': '01812345678'})
        status, data = self._call('/auth/otp/verify', {'phone': '01812345678', 'code': '000000x'})
        self.assertEqual(status, 401)
        status, data = self._call('/me', token='not-a-token')
        self.assertEqual(status, 401)

    def test_token_sliding_expiry_and_revoke(self):
        data = self._login('01412345678', name='Rina')
        token_rec = self.env['shonarga.api.token'].search(
            [('partner_id', '=', data['customer']['id'])])
        # Pretend it was last used long ago and expires soon.
        token_rec.write({'last_used_at': fields.Datetime.now() - timedelta(days=80),
                         'expires_at': fields.Datetime.now() + timedelta(days=10)})
        status, _me = self._call('/me', token=data['token'])
        self.assertEqual(status, 200)
        self.assertGreater(token_rec.expires_at, fields.Datetime.now() + timedelta(days=89))

        # Revoked from Odoo: the app must log in again.
        token_rec.partner_id.action_shonarga_revoke_app_logins()
        status, _me = self._call('/me', token=data['token'])
        self.assertEqual(status, 401)

        # Logout from the app also ends the token.
        data = self._login('01412345678')
        self._call('/auth/logout', {}, token=data['token'])
        status, _me = self._call('/me', token=data['token'])
        self.assertEqual(status, 401)

    def test_products_only_app_items(self):
        status, data = self._call('/products')
        self.assertEqual(status, 200)
        names = [p['name'] for p in data['products']]
        self.assertIn(self.milk.name, names)
        self.assertNotIn(self.hidden.name, names)

    def test_cod_order_and_dues(self):
        token = self._login('01912345678', name='Karim')['token']
        status, data = self._call('/orders', {'lines': [{'product_id': self.milk.id, 'quantity': 2}]},
                                  token=token)
        self.assertEqual(status, 400)
        self.assertEqual(data['error']['code'], 'address_required')

        self._call('/me', {'street': 'House 1', 'city': 'Dhaka'}, token=token)
        status, order = self._call('/orders', {
            'lines': [{'product_id': self.milk.id, 'quantity': 2}],
            'delivery_slot': 'evening', 'payment_method': 'cod',
        }, token=token)
        self.assertEqual(status, 201, order)
        self.assertEqual(order['status'], 'confirmed')
        self.assertEqual(order['amount_total'], 180.0)
        self.assertEqual(order['payment_status'], 'unpaid')
        self.assertIsNone(order['payment_url'])

        status, listing = self._call('/orders', token=token)
        self.assertEqual(listing['total'], 1)

        status, dues = self._call('/invoices', token=token)
        self.assertEqual(status, 200, dues)
        self.assertEqual(dues['total_due'], 180.0)

        # Another customer cannot read it.
        other = self._login('01612345678')['token']
        status, _data = self._call(f"/orders/{order['id']}", token=other)
        self.assertEqual(status, 404)

        status, cancelled = self._call(f"/orders/{order['id']}/cancel", {}, token=token)
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled['status'], 'cancelled')

    def test_online_order_has_payment_link(self):
        token = self._login('01512345678', name='Salma')['token']
        self._call('/me', {'street': 'House 9', 'city': 'Dhaka'}, token=token)
        status, order = self._call('/orders', {
            'lines': [{'product_id': self.milk.id, 'quantity': 1}], 'payment_method': 'online',
        }, token=token)
        self.assertEqual(status, 201, order)
        self.assertEqual(order['status'], 'awaiting_payment')
        self.assertIn('access_token=', order['payment_url'])

    def test_subscription_flow(self):
        token = self._login('01312345678', name='Nila')['token']
        self._call('/me', {'street': 'Flat 3B', 'city': 'Dhaka'}, token=token)
        status, sub = self._call('/subscriptions', {
            'lines': [{'product_id': self.milk.id, 'quantity': 1}],
            'frequency': 'daily', 'delivery_slot': 'morning',
        }, token=token)
        self.assertEqual(status, 201, sub)
        self.assertEqual(sub['state'], 'active')

        record = self.env['shonarga.subscription'].browse(sub['id'])
        tomorrow = fields.Date.context_today(record) + timedelta(days=1)
        self.env['shonarga.subscription']._cron_generate_orders()
        self.assertEqual(len(record.order_ids), 1)
        self.assertEqual(record.order_ids.shonarga_delivery_date, tomorrow)
        # Running again the same day makes no second order.
        self.env['shonarga.subscription']._cron_generate_orders()
        self.assertEqual(len(record.order_ids), 1)

        day_after = tomorrow + timedelta(days=1)
        status, sub = self._call(f"/subscriptions/{sub['id']}/skip",
                                 {'date': fields.Date.to_string(day_after)}, token=token)
        self.assertEqual(status, 200, sub)
        self.assertFalse(record._delivers_on(day_after))

        status, sub = self._call(f"/subscriptions/{sub['id']}/pause", {}, token=token)
        self.assertEqual(sub['state'], 'paused')
        status, sub = self._call(f"/subscriptions/{sub['id']}/resume", {}, token=token)
        self.assertEqual(sub['state'], 'active')
