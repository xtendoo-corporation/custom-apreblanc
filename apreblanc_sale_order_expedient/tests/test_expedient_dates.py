from datetime import timedelta

from odoo import fields
from odoo.exceptions import ValidationError

from .common import ExpedientBaseCase


class TestExpedientDates(ExpedientBaseCase):
    def _create_old_expedient(self):
        """Expediente en borrador abierto hace 10 días (le falta el plazo)."""
        order = self._create_sale_order(
            expedient_type="post_paid",
            person_under_study_id=self.study_partner.id,
            person_type="fisica",
            expedient_difficulty="simple",
        )
        self.assertEqual(order.state, "draft")
        start = fields.Datetime.now() - timedelta(days=10)
        order.write({"expedient_date_start": start, "date_order": start})
        return order, start

    def test_start_date_kept_when_confirmed(self):
        order, start = self._create_old_expedient()
        order.write({"deadline": "24"})
        self.assertEqual(order.state, "sale")
        self.assertNotEqual(order.date_order, start)
        self.assertEqual(order.expedient_date_start, start)

    def test_resolution_time_uses_expedient_start(self):
        order, start = self._create_old_expedient()
        order.write(
            {"deadline": "24", "expedient_date_end": start + timedelta(days=2)}
        )
        order.action_expedient_aprobada()
        self.assertEqual(order.expedient_date_end, start + timedelta(days=2))
        self.assertEqual(order.expedient_resolution_time, "2 días")

    def test_end_before_start_is_rejected(self):
        order, start = self._create_old_expedient()
        with self.assertRaises(ValidationError):
            order.write({"expedient_date_end": start - timedelta(hours=1)})

    def test_import_context_skips_dates_check(self):
        order, start = self._create_old_expedient()
        end = start - timedelta(days=1)
        order.with_context(skip_expedient_dates_check=True).write(
            {"expedient_date_end": end}
        )
        self.assertEqual(order.expedient_date_end, end)
