from odoo import _, api, exceptions, fields, models

# Estados en los que el expediente se considera cerrado
EXPEDIENT_CLOSED_STATES = ("aprobada", "rechazada")

# Datos del expediente que, una vez cerrado, solo puede modificar el grupo
# "Modificar expedientes cerrados".
EXPEDIENT_LOCKED_FIELDS = (
    "account_numbers",
    "authorization",
    "client_id",
    "date_reception",
    "deadline",
    "expedient_date_end",
    "expedient_date_start",
    "expedient_difficulty",
    "expedient_manager_id",
    "expedient_notes",
    "expedient_number",
    "expedient_state",
    "expedient_type",
    "onedrive_document_ids",
    "partner_id",
    "partner_invoice_id",
    "partner_shipping_id",
    "parts_involved",
    "payment_term_id",
    "person_type",
    "person_under_study_id",
    "pre_paid_expedient_id",
    "pricelist_id",
    "request",
    "sale_order_template_id",
    "sub_cartera_id",
    "summary",
    "validity_date",
)

# Excepción: con una post-incidencia activa cualquier usuario puede editarlos
POST_INCIDENCIA_EDITABLE_FIELDS = ("authorization", "request", "summary")


class SaleOrder(models.Model):
    """Bloqueo en servidor de los expedientes cerrados."""

    _inherit = "sale.order"

    # Los cambios de estos datos quedan registrados en el chatter
    client_id = fields.Char(tracking=True)
    date_reception = fields.Date(tracking=True)
    deadline = fields.Selection(tracking=True)
    expedient_date_end = fields.Datetime(tracking=True)
    expedient_date_start = fields.Datetime(tracking=True)
    expedient_difficulty = fields.Selection(tracking=True)
    expedient_number = fields.Char(tracking=True)
    person_type = fields.Selection(tracking=True)
    sub_cartera_id = fields.Many2one(tracking=True)

    @api.model
    def _user_can_edit_closed_expedients(self):
        """Solo el grupo "Modificar expedientes cerrados" (y el propio sistema).

        Ni los administradores de Odoo ni los de expedientes tienen este
        privilegio por serlo. El grupo tampoco da acceso a datos económicos.
        """
        return self.env.su or self.env.user.has_group(
            "apreblanc_sale_order_expedient.group_expedient_closed_editor"
        )

    @api.depends_context("uid")
    def _compute_is_expedient_admin(self):
        """Sustituye al cálculo base, que incluía a los administradores de Odoo."""
        is_admin = self._user_can_edit_closed_expedients()
        for record in self:
            record.is_expedient_admin = is_admin

    @api.constrains("expedient_state")
    def _check_expedient_date_end(self):
        # sudo: rellenar la fecha de fin al cerrar es un ajuste automático,
        # no una edición del usuario
        return super(SaleOrder, self.sudo())._check_expedient_date_end()

    def _is_closed_expedient(self):
        self.ensure_one()
        return (
            self.expedient_type not in (False, "none")
            and self.expedient_state in EXPEDIENT_CLOSED_STATES
        )

    def _expedient_value_changes(self, field_name, value):
        """Indica si escribir `value` cambia realmente el valor actual."""
        self.ensure_one()
        field = self._fields[field_name]
        if field.type in ("one2many", "many2many"):
            return bool(value)
        new_value = field.convert_to_record(field.convert_to_cache(value, self), self)
        return new_value != self[field_name]

    def _check_closed_expedient_lock(self, vals):
        """Impide modificar los datos de un expediente cerrado sin el privilegio.

        Se comprueba en servidor para que se aplique igual desde el formulario,
        los botones de estado, las importaciones o la API.
        """
        locked_fields = [name for name in EXPEDIENT_LOCKED_FIELDS if name in vals]
        if not locked_fields or self._user_can_edit_closed_expedients():
            return
        for order in self:
            if not order._is_closed_expedient():
                continue
            changed = [
                name
                for name in locked_fields
                if not (
                    order.post_incidencia_activa
                    and name in POST_INCIDENCIA_EDITABLE_FIELDS
                )
                and order._expedient_value_changes(name, vals[name])
            ]
            if changed:
                labels = self.fields_get(changed, ["string"])
                raise exceptions.AccessError(
                    _(
                        "El expediente %s está cerrado y solo puede modificarlo "
                        "un usuario autorizado.\n\nCampos: %s"
                    )
                    % (
                        order.name,
                        ", ".join(labels[name]["string"] for name in changed),
                    )
                )

    def write(self, vals):
        self._check_closed_expedient_lock(vals)
        return super().write(vals)
