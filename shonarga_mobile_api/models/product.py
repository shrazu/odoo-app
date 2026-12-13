from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    shonarga_app_available = fields.Boolean(
        string='Available in App',
        help='Show this product in the Shonarga customer app.',
    )
    shonarga_app_sequence = fields.Integer(string='App Sort Order', default=10)
