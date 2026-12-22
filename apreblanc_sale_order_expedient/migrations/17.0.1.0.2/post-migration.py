from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Recalcular el tiempo de resolución con la fecha de inicio del expediente.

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
