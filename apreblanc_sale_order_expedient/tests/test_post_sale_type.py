from .common import ExpedientBaseCase


class TestPostSaleType(ExpedientBaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        types = cls.env["sale.order.type"]
        for sale_type in types.search([("name", "ilike", "post")]):
            sale_type.name = f"Tipo renombrado {sale_type.id}"
        cls.post_type = types.create({"name": "Post Pagado"})

    def test_expedient_gets_post_type(self):
        order = self._create_sale_order(
            name="POST/TEST/1", expedient_type="post_paid"
        )
        self.assertEqual(order.type_id, self.post_type)
        self.assertEqual(order.name, "POST/TEST/1")

    def test_order_named_post_gets_post_type(self):
        order = self._create_sale_order(name="POST/TEST/2")
        self.assertEqual(order.type_id, self.post_type)

    def test_normal_order_keeps_default_type(self):
        order = self._create_sale_order()
        self.assertNotEqual(order.type_id, self.post_type)

    def test_type_and_name_kept_when_partner_changes(self):
        order = self._create_sale_order(
            name="POST/TEST/3", expedient_type="post_paid"
        )
        order.partner_id = self.env["res.partner"].create({"name": "Otro"})
        self.assertEqual(order.type_id, self.post_type)
        self.assertEqual(order.name, "POST/TEST/3")
