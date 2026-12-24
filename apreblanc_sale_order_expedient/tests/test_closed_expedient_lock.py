from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import Form, new_test_user

from .common import ExpedientBaseCase


class TestClosedExpedientLock(ExpedientBaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(
            cls.env, "exp_user", groups="sales_team.group_sale_manager"
        )
        cls.system_user = new_test_user(
            cls.env,
            "exp_system",
            groups="base.group_system,sales_team.group_sale_manager",
        )
        cls.expedient_admin = new_test_user(
            cls.env,
            "exp_admin",
            groups="apreblanc_sale_order_expedient.group_expedient_admin",
        )
        # Mismo perfil que un usuario de expedientes, más el nuevo permiso
        cls.editor = new_test_user(
            cls.env,
            "exp_editor",
            groups="sales_team.group_sale_salesman_all_leads,"
            "apreblanc_sale_order_expedient.group_expedient_postpago,"
            "apreblanc_sale_order_expedient.group_expedient_closed_editor",
        )

    def _create_expedient(self):
        return self._create_sale_order(
            expedient_type="post_paid",
            client_id="LOCK",
            person_under_study_id=self.study_partner.id,
            person_type="fisica",
            expedient_difficulty="simple",
            deadline="24",
        )

    def _create_closed(self, action="action_expedient_aprobada"):
        order = self._create_expedient()
        getattr(order.with_user(self.user), action)()
        return order

    def test_user_can_close_open_expedient(self):
        self.assertEqual(self._create_closed().expedient_state, "aprobada")
        order = self._create_expedient()
        order.client_id = "LOCK2"
        order.with_user(self.user).action_expedient_rechazada()
        self.assertEqual(order.expedient_state, "rechazada")

    def test_state_written_directly_fills_end_date(self):
        order = self._create_expedient()
        order.with_user(self.user).write({"expedient_state": "aprobada"})
        self.assertTrue(order.expedient_date_end)

    def test_closed_expedient_locked(self):
        order = self._create_closed()
        now = fields.Datetime.now()
        for user in (self.user, self.system_user, self.expedient_admin):
            for vals in (
                {"expedient_date_start": now - timedelta(days=5)},
                {"expedient_date_end": now + timedelta(days=5)},
                {"person_type": "juridica"},
                {"deadline": "48"},
                {"expedient_notes": "cambio"},
                {"summary": "<p>cambio</p>"},
                {"partner_id": self.study_partner.id},
            ):
                with self.subTest(user=user.login, vals=vals):
                    with self.assertRaises(AccessError):
                        order.with_user(user).write(vals)

    def test_closed_expedient_cannot_be_reopened(self):
        for index, action in enumerate(
            ("action_expedient_aprobada", "action_expedient_rechazada")
        ):
            order = self._create_closed(action)
            for method in (
                "action_expedient_pendiente_documentacion",
                "action_expedient_cancelada",
            ):
                with self.subTest(action=action, method=method):
                    with self.assertRaises(AccessError):
                        getattr(order.with_user(self.user), method)()
            order.client_id = "DONE%s" % index

    def test_editor_can_edit(self):
        order = self._create_closed()
        start = fields.Datetime.now() - timedelta(days=5)
        order.with_user(self.editor).write(
            {
                "expedient_date_start": start,
                "expedient_date_end": start + timedelta(days=2),
                "person_type": "juridica",
            }
        )
        self.assertEqual(order.expedient_resolution_time, "2 días")
        self.assertEqual(order.person_type, "juridica")

    def test_changes_are_tracked(self):
        order = self._create_closed()
        self.flush_tracking()
        order.with_user(self.editor).write({"person_type": "juridica"})
        self.flush_tracking()
        tracked = order.message_ids.tracking_value_ids.mapped("field_id.name")
        self.assertIn("person_type", tracked)

    def flush_tracking(self):
        self.env.flush_all()
        self.cr.precommit.run()

    def test_form_start_date_editable_only_for_editor(self):
        order = self._create_closed().with_context(show_as_expedient=True)
        start = fields.Datetime.now() - timedelta(days=3)
        with Form(order.with_user(self.editor)) as form:
            form.expedient_date_start = start
            form.person_type = "juridica"
        self.assertEqual(order.expedient_date_start, start.replace(microsecond=0))
        with self.assertRaises(AssertionError):
            with Form(order.with_user(self.user)) as form:
                form.expedient_date_start = start

    def test_unrelated_and_unchanged_values_allowed(self):
        order = self._create_closed().with_user(self.user)
        order.write({"client_order_ref": "REF", "person_type": "fisica"})
        self.assertEqual(order.client_order_ref, "REF")

    def test_post_incidencia_exception(self):
        order = self._create_closed().with_user(self.user)
        order.write({"post_incidencia_activa": True})
        order.write({"summary": "<p>Revisado</p>"})
        self.assertIn("Revisado", order.summary)
        with self.assertRaises(AccessError):
            order.write({"person_type": "juridica"})

    def _return_command(self):
        return {
            "expedient_return_history_ids": [
                (0, 0, {"return_reason_id": self.return_reason.id})
            ]
        }

    def test_returns_locked_when_closed(self):
        for index, action in enumerate(
            ("action_expedient_aprobada", "action_expedient_rechazada")
        ):
            order = self._create_expedient()
            # Antes de cerrar, el equipo registra devoluciones con normalidad
            order.with_user(self.user).write(self._return_command())
            self.assertEqual(order.expedient_state, "pendiente_documentacion")
            getattr(order.with_user(self.user), action)()
            state = order.expedient_state
            for post_incidencia in (False, True):
                order.post_incidencia_activa = post_incidencia
                as_user = order.with_user(self.user)
                history = as_user.expedient_return_history_ids
                with self.subTest(state=state, post_incidencia=post_incidencia):
                    with self.assertRaises(AccessError):
                        as_user.write(self._return_command())
                    with self.assertRaises(AccessError):
                        as_user.return_reason_id = self.return_reason
                        as_user.action_register_return()
                    with self.assertRaises(AccessError):
                        history.write({"notes": "cambio"})
                    with self.assertRaises(AccessError):
                        history.unlink()
            self.assertEqual(len(order.expedient_return_history_ids), 1)
            self.assertEqual(order.expedient_state, state)
            order.client_id = "RET%s" % index

    def test_editor_can_register_return_when_closed(self):
        order = self._create_closed()
        order.with_user(self.editor).write(self._return_command())
        self.assertEqual(len(order.expedient_return_history_ids), 1)
        self.assertEqual(order.expedient_state, "pendiente_documentacion")

    def test_closed_expedient_can_be_invoiced(self):
        order = self._create_closed()
        order.order_line.qty_delivered = 1
        invoicer = new_test_user(
            self.env,
            "exp_invoicer",
            groups="sales_team.group_sale_manager,account.group_account_invoice",
        )
        invoice = order.with_user(invoicer)._create_invoices()
        self.assertTrue(invoice)

    def test_editor_gets_no_economic_access(self):
        def menus(user):
            visible = self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
            return {
                xmlid
                for xmlid in (
                    "sale.menu_sale_order",
                    "sale.menu_sale_quotations",
                    "apreblanc_sale_order_expedient.menu_sale_order_expedient",
                    "apreblanc_sale_order_expedient.menu_sale_order_expedient_admin",
                    "apreblanc_sale_order_expedient.menu_sale_order_prepaid_admin",
                )
                if self.env.ref(xmlid).id in visible
            }

        self.assertEqual(
            menus(self.editor),
            {"apreblanc_sale_order_expedient.menu_sale_order_expedient"},
        )

    def test_state_locked_even_with_post_incidencia(self):
        """Ni con post-incidencia activa se puede cambiar el estado."""
        for index, action in enumerate(
            ("action_expedient_aprobada", "action_expedient_rechazada")
        ):
            order = self._create_closed(action)
            state = order.expedient_state
            as_user = order.with_user(self.user)
            as_user.write({"post_incidencia_activa": True})
            for method in (
                "action_expedient_pendiente_documentacion",
                "action_expedient_cancelada",
            ):
                with self.subTest(state=state, method=method):
                    with self.assertRaises(AccessError):
                        getattr(as_user, method)()
            for new_state in ("creada", "pendiente_documentacion", "cancelada"):
                with self.subTest(state=state, new_state=new_state):
                    with self.assertRaises(AccessError):
                        as_user.write({"expedient_state": new_state})
            as_user.write(
                {
                    "request": "<p>a</p>",
                    "summary": "<p>b</p>",
                    "authorization": "<p>c</p>",
                }
            )
            self.assertEqual(order.expedient_state, state)
            order.client_id = "PI%s" % index

    def test_editor_can_change_state(self):
        order = self._create_closed().with_user(self.editor)
        order.action_expedient_pendiente_documentacion()
        self.assertEqual(order.expedient_state, "pendiente_documentacion")
