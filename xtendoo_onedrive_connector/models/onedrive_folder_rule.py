# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class OneDriveFolderRule(models.Model):
    """Carpeta de cartera de OneDrive que corresponde a una sub cartera de Odoo.

    Los expedientes (sale.order) cuya "Sub cartera" (o, si no tiene, su cliente) tenga regla cuelgan de
    ``Unidad técnica / Carteras / <ruta de la regla> / <expediente>``. Sin regla van
    a la carpeta GENERAL.
    """
    _name = 'onedrive.folder.rule'
    _description = 'Carpeta de OneDrive por sub cartera'
    _order = 'folder_path'

    sub_cartera_id = fields.Many2one(
        'res.partner', 'Sub cartera', required=True, ondelete='cascade',
        help='Contacto que se elige en el campo "Sub cartera" del expediente o, si esta vacio, '
             'el cliente del expediente.')
    folder_path = fields.Char(
        'Carpeta de la cartera', required=True,
        help='Ruta dentro de "Carteras", separada por "/". Por ejemplo: CAIXA o CERBERUS/APPLE.')

    _sql_constraints = [
        ('sub_cartera_unique', 'unique(sub_cartera_id)',
         'Esa sub cartera ya tiene una carpeta asignada.'),
    ]

    @api.model
    def _split_path(self, path):
        return [s.strip() for s in (path or '').replace('\\', '/').split('/') if s.strip()]

    @api.constrains('folder_path')
    def _check_folder_path(self):
        for rule in self:
            if not self._split_path(rule.folder_path):
                raise ValidationError(_('La carpeta de la cartera no puede estar vacía.'))

    def get_segments(self):
        self.ensure_one()
        return self._split_path(self.folder_path)
