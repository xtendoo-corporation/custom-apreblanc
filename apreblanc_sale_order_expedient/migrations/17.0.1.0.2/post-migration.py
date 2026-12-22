import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Recalcular el tiempo de resolución y poner tipo Post Pagado a los POST.

    Se conservan write_date y write_uid: el listado se ordena por última
    modificación y el recálculo no es una modificación del usuario.
    """
    if not version:
        return
    cr.execute(
        """
        CREATE TEMPORARY TABLE tmp_expedient_write_info ON COMMIT DROP AS
        SELECT id, write_date, write_uid
          FROM sale_order
         WHERE expedient_type IN ('post_paid', 'pre_paid')
        """
    )
    env = api.Environment(cr, SUPERUSER_ID, {})
    # Por SQL: con write(), sale_order_type renumeraría los pedidos en borrador
    # y se recalcularían tarifas y plazos de pago.
    sale_type = env["sale.order"]._get_expedient_sale_order_type("post_paid")
    if sale_type and "post" in sale_type.name.lower():
        cr.execute(
            """
            UPDATE sale_order
               SET type_id = %s
             WHERE name LIKE 'POST%%'
               AND type_id IS DISTINCT FROM %s
            """,
            (sale_type.id, sale_type.id),
        )
        _logger.info(
            "%s pedidos POST pasados al tipo %s", cr.rowcount, sale_type.name
        )
        env.invalidate_all()
    cr.execute("SELECT id FROM tmp_expedient_write_info")
    orders = env["sale.order"].browse([row[0] for row in cr.fetchall()])
    env.add_to_compute(
        env["sale.order"]._fields["expedient_resolution_time"], orders
    )
    env.flush_all()
    cr.execute(
        """
        UPDATE sale_order so
           SET write_date = tmp.write_date,
               write_uid = tmp.write_uid
          FROM tmp_expedient_write_info tmp
         WHERE so.id = tmp.id
           AND so.write_date IS DISTINCT FROM tmp.write_date
        """
    )
    env.invalidate_all()
