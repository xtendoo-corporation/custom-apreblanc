from odoo import models, fields, api, _
from odoo.exceptions import AccessError
import logging
from markupsafe import escape, Markup
_logger = logging.getLogger(__name__)
class SaleOrderExpedientReturnHistory(models.Model):
    _name = 'sale.order.expedient.return.history'
    _description = 'Expedient Return History'
    _order = 'return_date desc'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    # Campos básicos
    sale_order_id = fields.Many2one('sale.order', string='Expedient', required=True, ondelete='cascade', tracking=True)
    return_date = fields.Datetime(string='Return Date & Time', required=True, tracking=True)
    return_reason_id = fields.Many2one('expedient.return.reason', string='Return Reason', required=True, tracking=True)
    notes = fields.Text(string='Notes', tracking=True)
    user_id = fields.Many2one('res.users', string='User', tracking=True)
    def _get_sale_order_chatter_message(self):
        self.ensure_one()
        return_date = fields.Datetime.to_string(self.return_date) if self.return_date else "Not set"
        reason = self.return_reason_id.display_name or "Unknown reason"
        user_name = self.user_id.display_name or self.env.user.display_name
        notes_html = ""
        if self.notes:
            notes_html = "<li><b>Notas:</b> %s</li>" % escape(self.notes)
        html_message = (
            "<b>Devolución registrada</b>"
            "<ul>"
            "<li><b>Fecha:</b> %s</li>"
            "<li><b>Motivo:</b> %s</li>"
            "<li><b>Usuario:</b> %s</li>"
            "%s"
            "</ul>"
        ) % (
            escape(return_date),
            escape(reason),
            escape(user_name),
            notes_html,
        )
        return Markup(html_message)
    # Método para proporcionar valores predeterminados de forma segura
    @api.model
    def default_get(self, fields_list):
        """Proporcionar valores predeterminados de manera segura"""
        defaults = super(SaleOrderExpedientReturnHistory, self).default_get(fields_list)
        # Añadir valores predeterminados de forma segura
        now = fields.Datetime.now()
        if 'return_date' in fields_list and 'return_date' not in defaults:
            defaults['return_date'] = now
        if 'user_id' in fields_list and 'user_id' not in defaults:
            defaults['user_id'] = self.env.user.id
        return defaults
    def _check_closed_expedient_lock(self):
        """Las devoluciones de un expediente cerrado también están bloqueadas."""
        for order in self.sale_order_id:
            if (
                order._is_closed_expedient()
                and not order._user_can_edit_closed_expedients()
            ):
                raise AccessError(
                    _(
                        "El expediente %s está cerrado y solo un usuario autorizado "
                        "puede registrar, modificar o eliminar sus devoluciones."
                    )
                    % order.name
                )
    # Método create mejorado para tracking completo
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._check_closed_expedient_lock()
        # Cambiar el estado de los expedientes a "pendiente de documentación" SIEMPRE que haya una devolución
        for record in records:
            if record.sale_order_id and record.sale_order_id.expedient_type in ['post_paid', 'pre_paid']:
                expedient = record.sale_order_id
                expedient.message_post(
                    body=record._get_sale_order_chatter_message(),
                    subtype_xmlid='mail.mt_note'
                )
                # Si el expediente estaba cerrado, aquí solo llega un usuario autorizado
                expedient.write({
                    'expedient_state': 'pendiente_documentacion'
                })
                # Añadir mensaje en el chatter del expediente
                expedient.message_post(
                    body=_("Estado cambiado a 'Pendiente de Documentación' debido a la devolución creada el %s") % record.return_date,
                    subtype_xmlid='mail.mt_note'
                )
        return records
    def write(self, vals):
        """Override write to add tracking message when return history is updated."""
        self._check_closed_expedient_lock()
        result = super(SaleOrderExpedientReturnHistory, self).write(vals)
        if 'sale_order_id' in vals:
            self._check_closed_expedient_lock()
        # Track significant changes
        if any(field in vals for field in ['return_reason_id', 'return_date', 'notes']):
            for record in self:
                message = _("Return history entry updated")
                record.message_post(body=message, message_type='notification')
        return result
    def unlink(self):
        """Override unlink to add tracking message when return history is deleted."""
        self._check_closed_expedient_lock()
        for record in self:
            if record.sale_order_id:
                record.sale_order_id.message_post(
                    body=_("Return history entry deleted: %s") % (record.return_reason_id.name or _("Unknown reason")),
                    message_type='notification'
                )
        return super(SaleOrderExpedientReturnHistory, self).unlink()
