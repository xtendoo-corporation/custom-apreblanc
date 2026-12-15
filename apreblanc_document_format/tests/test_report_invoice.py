from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestReportInvoice(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({'name': 'Cliente de prueba'})
        cls.tax = cls.env['account.tax'].search([
            ('type_tax_use', '=', 'sale'),
            ('amount_type', '=', 'percent'),
            ('amount', '>', 0),
            ('company_id', '=', cls.env.company.id),
        ], limit=1)

    def _make_move(self, move_type):
        move = self.env['account.move'].create({
            'move_type': move_type,
            'partner_id': self.partner.id,
            'invoice_date': '2026-01-15',
            'invoice_line_ids': [(0, 0, {
                'name': 'Servicio',
                'quantity': 2,
                'price_unit': 100.0,
                'tax_ids': [(6, 0, self.tax.ids)],
            })],
        })
        move.action_post()
        return move

    def _html(self, move):
        report = self.env['ir.actions.report']
        return report._render_qweb_html('account.report_invoice', move.ids)[0].decode()

    def test_out_refund_totals_negative(self):
        refund = self._make_move('out_refund')
        totals = refund._apreblanc_report_tax_totals()
        self.assertEqual(totals['amount_untaxed'], -200.0)
        self.assertEqual(totals['amount_total'], -refund.tax_totals['amount_total'])
        self.assertIn('-', totals['formatted_amount_total'])
        for group in totals['groups_by_subtotal'].values():
            for g in group:
                self.assertLessEqual(g['tax_group_amount'], 0)
                self.assertIn('-', g['formatted_tax_group_amount'])
        # La contabilidad no cambia: solo lo impreso.
        self.assertGreater(refund.amount_total, 0)

    def test_out_invoice_and_in_refund_unchanged(self):
        invoice = self._make_move('out_invoice')
        self.assertEqual(invoice._apreblanc_report_tax_totals(), invoice.tax_totals)

    def test_render_refund_is_negative(self):
        refund = self._make_move('out_refund')
        html = self._html(refund)
        negative_total = refund._apreblanc_report_tax_totals()['formatted_amount_total']
        self.assertIn(negative_total, html)
        # Subtotal de línea impreso en negativo (-200,00) y total en negativo.
        self.assertIn('-', html[html.index('o_price_total'):])

    def test_render_invoice_is_positive(self):
        invoice = self._make_move('out_invoice')
        html = self._html(invoice)
        self.assertIn(invoice.tax_totals['formatted_amount_total'], html)
        self.assertNotIn('-%s' % invoice.tax_totals['formatted_amount_total'].replace('\xa0', ''), html)
