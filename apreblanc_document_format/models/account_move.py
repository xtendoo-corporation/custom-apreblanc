from odoo import models
from odoo.tools.misc import formatLang


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _apreblanc_is_negative_in_report(self):
        """Las rectificativas de cliente se imprimen con importes negativos."""
        self.ensure_one()
        return self.move_type == 'out_refund'

    def _apreblanc_report_tax_totals(self):
        """``tax_totals`` listo para imprimir: en negativo si es rectificativa de cliente.

        Solo cambia lo que se imprime; los importes contables no se modifican.
        """
        self.ensure_one()
        totals = self.tax_totals or {}
        if not totals or not self._apreblanc_is_negative_in_report():
            return totals
        currency = self.currency_id

        def neg(value):
            return (-value) or 0.0  # evita "-0.00"

        def fmt(value):
            return formatLang(self.env, value, currency_obj=currency)

        res = dict(totals)
        for key in ('amount_total', 'amount_untaxed', 'rounding_amount'):
            if key in res:
                res[key] = neg(res[key])
                formatted = 'formatted_%s' % key
                if formatted in res:
                    res[formatted] = fmt(res[key])

        res['subtotals'] = []
        for subtotal in totals.get('subtotals', []):
            subtotal = dict(subtotal)
            subtotal['amount'] = neg(subtotal['amount'])
            subtotal['formatted_amount'] = fmt(subtotal['amount'])
            if 'amount_company_currency' in subtotal:
                subtotal['amount_company_currency'] = neg(subtotal['amount_company_currency'])
            res['subtotals'].append(subtotal)

        res['groups_by_subtotal'] = {}
        for name, groups in totals.get('groups_by_subtotal', {}).items():
            new_groups = []
            for group in groups:
                group = dict(group)
                for key in ('tax_group_amount', 'tax_group_base_amount'):
                    group[key] = neg(group[key])
                    group['formatted_%s' % key] = fmt(group[key])
                for key in ('tax_group_amount_company_currency', 'tax_group_base_amount_company_currency'):
                    if key in group:
                        group[key] = neg(group[key])
                new_groups.append(group)
            res['groups_by_subtotal'][name] = new_groups
        return res
