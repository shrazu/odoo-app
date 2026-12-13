{
    'name': 'Shonarga Mobile API',
    'version': '19.0.1.0.0',
    'summary': 'JSON API for the Shonarga customer app: phone login, products, orders, '
               'milk subscriptions and payment status',
    'description': """
Backend for the Shonarga Android app (milk delivery).

* Phone number + one-time code (OTP) login, with app tokens per customer
* Product list for items marked "Available in app"
* One-time orders, created as normal Sales orders
* Daily or weekly milk subscriptions with pause, resume and skip a day;
  a daily scheduled action turns them into Sales orders
* Order, delivery and payment status, invoices and dues for the customer
""",
    'author': 'Shamim Hossen Razu',
    'category': 'Sales',
    'license': 'LGPL-3',
    'depends': ['sale_management', 'sale_stock', 'account'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'data/ir_config_parameter_data.xml',
        'data/ir_cron_data.xml',
        'views/product_views.xml',
        'views/sale_order_views.xml',
        'views/shonarga_subscription_views.xml',
        'views/shonarga_api_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': False,
}
