# -*- coding: utf-8 -*-
"""Sincronizacion de adjuntos de Odoo (chatter) hacia OneDrive.

Flujo:
  1. Un adjunto asociado a un registro de un modelo configurado (por defecto
     sale.order) genera una fila ``onedrive.attachment.sync`` en estado *pending*
     (ver models/ir_attachment.py). No se hace ninguna llamada de red ahi.
  2. Un cron (``_cron_process_pending``) sube los pendientes a OneDrive en segundo
     plano, con reintentos. Odoo sigue siendo la fuente de verdad: el archivo no se
     borra de Odoo ni se borra nunca en OneDrive.

Carpeta destino:  <raiz>/Unidad técnica/Carteras/<cartera>/<carpeta del registro>/<archivo>
  <raiz>  = onedrive_root_path de la configuracion (puede ir vacia: entonces la estructura
            cuelga de la carpeta de SharePoint detectada).
  <cartera> = carpeta de la regla ``onedrive.folder.rule`` de la "Sub cartera" del expediente
            o, si no tiene, de su cliente (CAIXA, BBVA, CERBERUS/APPLE...). Sin regla, y para todo lo que no es un
            expediente, GENERAL.
  <carpeta del registro> = persona-client_id-expediente (ventas) o display_name.
El ID de la carpeta de cada registro se guarda en ``onedrive.folder.map`` para no
buscar por nombre (OneDrive permite renombrar y la busqueda seria fragil).
"""
import logging
import mimetypes
import os
import re
import urllib.parse
from html import escape

import requests

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

GRAPH = 'https://graph.microsoft.com/v1.0'
SIMPLE_UPLOAD_LIMIT = 4 * 1024 * 1024   # Graph: PUT simple hasta 4 MB
CHUNK_SIZE = 320 * 1024 * 32            # 10 MiB, multiplo de 320 KiB (requisito de Graph)
MAX_ATTEMPTS = 5
CRON_BATCH = 25
CRON_LOCK_KEY = 702417002               # advisory lock: un solo cron a la vez


def _sanitize_name(name, default='SIN_NOMBRE', max_len=150):
    """Nombre valido para OneDrive (sin caracteres reservados, sin punto/espacio final)."""
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name or '').strip().rstrip('.').strip()
    if len(safe) > max_len:
        base, dot, ext = safe.rpartition('.')
        if dot and 0 < len(ext) <= 10:
            safe = base[:max_len - len(ext) - 1] + '.' + ext
        else:
            safe = safe[:max_len]
    return safe or default


# Extensiones para las que el visor de OneDrive suele ofrecer vista previa.
PREVIEWABLE_EXTENSIONS = {
    'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'odt', 'ods', 'odp', 'rtf', 'csv', 'txt',
    'pdf', 'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff', 'webp', 'heic', 'svg',
    'mp4', 'mov', 'mp3', 'wav',
}
# Extension preferida por tipo MIME (mimetypes.guess_extension varia entre versiones).
MIME_EXTENSIONS = {
    'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif', 'image/webp': '.webp',
    'application/pdf': '.pdf', 'text/plain': '.txt', 'text/csv': '.csv',
}
UNKNOWN_MIMETYPES = ('application/octet-stream', 'binary/octet-stream', False, None, '')


def _has_extension(name):
    ext = os.path.splitext(name or '')[1]
    return bool(ext) and 1 < len(ext) <= 6 and ext[1:].isalnum()


def _ensure_extension(name, mimetype):
    """Anade la extension segun el tipo MIME si el nombre no tiene (p. ej. un UUID).

    OneDrive deduce el tipo del archivo por la extension: sin ella lo trata como
    octet-stream y no ofrece vista previa."""
    name = name or ''
    if _has_extension(name) or mimetype in UNKNOWN_MIMETYPES:
        return name
    ext = MIME_EXTENSIONS.get(mimetype) or mimetypes.guess_extension(mimetype)
    return name + ext if ext else name


def can_preview_name(name, mimetype=None):
    """True si es probable que OneDrive pueda previsualizar un archivo con ese nombre/tipo."""
    ext = os.path.splitext(name or '')[1][1:].lower()
    if ext:
        return ext in PREVIEWABLE_EXTENSIONS
    return bool(mimetype) and (mimetype.startswith(('image/', 'video/', 'audio/')) or mimetype == 'application/pdf')


class OneDriveFolderMap(models.Model):
    _name = 'onedrive.folder.map'
    _description = 'Carpeta de OneDrive asociada a un registro de Odoo'

    res_model = fields.Char(required=True, index=True)
    res_id = fields.Integer(required=True, index=True)
    folder_item_id = fields.Char('ID de carpeta en OneDrive', required=True)
    folder_path = fields.Char('Ruta')

    _sql_constraints = [
        ('record_unique', 'unique(res_model, res_id)',
         'Ya existe una carpeta asociada a este registro.'),
    ]


class OneDriveAttachmentSync(models.Model):
    _name = 'onedrive.attachment.sync'
    _description = 'Adjunto de Odoo sincronizado con OneDrive'
    _order = 'id desc'

    attachment_id = fields.Many2one('ir.attachment', 'Adjunto', required=True, ondelete='cascade', index=True)
    name = fields.Char('Nombre', readonly=True)
    res_model = fields.Char('Modelo', readonly=True, index=True)
    res_id = fields.Integer('ID del registro', readonly=True)
    record_name = fields.Char('Registro', readonly=True)
    file_size = fields.Float('Tamaño (bytes)', digits=(16, 0), readonly=True)
    state = fields.Selection([
        ('pending', 'Pendiente'),
        ('done', 'Subido'),
        ('error', 'Error'),
        ('skipped', 'Omitido'),
    ], default='pending', required=True, index=True)
    attempts = fields.Integer('Intentos', default=0, readonly=True)
    last_error = fields.Text('Último error', readonly=True)
    onedrive_item_id = fields.Char('ID en OneDrive', readonly=True)
    web_url = fields.Char('Enlace OneDrive', readonly=True)
    onedrive_path = fields.Char('Ruta en OneDrive', readonly=True)
    date_synced = fields.Datetime('Fecha de subida', readonly=True)
    can_preview = fields.Boolean('Admite vista previa', compute='_compute_can_preview')

    @api.depends('onedrive_path', 'name', 'state')
    def _compute_can_preview(self):
        for rec in self:
            name = (rec.onedrive_path or '').rsplit('/', 1)[-1] or rec.name
            rec.can_preview = rec.state == 'done' and can_preview_name(name)

    _sql_constraints = [
        ('attachment_unique', 'unique(attachment_id)',
         'Este adjunto ya esta en la cola de sincronizacion.'),
    ]

    # ------------------------------------------------------------------
    # Encolado (sin red)
    # ------------------------------------------------------------------
    @api.model
    def _get_sync_settings(self):
        settings = self.env['onedrive.settings'].sudo().search([], limit=1)
        if not settings or not settings.attachment_sync_enabled:
            return None
        return settings

    @api.model
    def _enqueue_attachments(self, attachments):
        """Crea filas pendientes para los adjuntos que cumplan las reglas."""
        settings = self._get_sync_settings()
        if not settings:
            return
        todo = attachments.sudo().filtered(
            lambda a: a.res_id and not a.res_field and a.type == 'binary'
            and settings._attachment_model_allowed(a.res_model))
        if not todo:
            return
        existing = self.sudo().search([('attachment_id', 'in', todo.ids)]).attachment_id
        for att in todo - existing:
            record = self.env[att.res_model].sudo().browse(att.res_id).exists()
            self.sudo().create({
                'attachment_id': att.id,
                'name': att.name,
                'res_model': att.res_model,
                'res_id': att.res_id,
                'record_name': record.display_name if record else False,
                'file_size': att.file_size,
            })

    # ------------------------------------------------------------------
    # Cron
    # ------------------------------------------------------------------
    @api.model
    def _cron_process_pending(self, limit=CRON_BATCH):
        settings = self._get_sync_settings()
        if not settings:
            return {'processed': 0, 'done': 0, 'failed': 0}
        cr = self.env.cr
        cr.execute('SELECT pg_try_advisory_lock(%s)', (CRON_LOCK_KEY,))
        if not cr.fetchone()[0]:
            _logger.info('[OneDrive adjuntos] otro proceso ya esta subiendo adjuntos')
            return {'processed': 0, 'done': 0, 'failed': 0}
        stats = {'processed': 0, 'done': 0, 'failed': 0}
        try:
            try:
                token = self.env['onedrive.service']._get_token()
            except Exception as e:
                _logger.warning('[OneDrive adjuntos] no se pudo obtener token: %s', e)
                return stats
            pending = self.sudo().search(
                [('state', '=', 'pending'), ('attempts', '<', MAX_ATTEMPTS)],
                order='attempts, id', limit=limit)
            for rec in pending:
                stats['processed'] += 1
                try:
                    with cr.savepoint():
                        rec._process_one(token, settings)
                    stats['done'] += 1
                except Exception as e:  # noqa: BLE001 - cualquier fallo se reintenta
                    stats['failed'] += 1
                    rec._mark_failed(e)
                cr.commit()
                self.env.invalidate_all()
        finally:
            try:
                cr.execute('SELECT pg_advisory_unlock(%s)', (CRON_LOCK_KEY,))
            except Exception:
                _logger.warning('[OneDrive adjuntos] no se pudo liberar el lock (se libera al cerrar la conexion)')
        _logger.info('[OneDrive adjuntos] procesados=%(processed)s ok=%(done)s fallidos=%(failed)s', stats)
        return stats

    def _mark_failed(self, error):
        self.ensure_one()
        attempts = self.attempts + 1
        _logger.warning('[OneDrive adjuntos] fallo subiendo %s (intento %s): %s', self.name, attempts, error)
        self.write({
            'attempts': attempts,
            'last_error': str(error)[:2000],
            'state': 'error' if attempts >= MAX_ATTEMPTS else 'pending',
        })

    def action_open_onedrive(self):
        self.ensure_one()
        if not self.web_url:
            raise UserError(_('Este adjunto todavía no está en OneDrive.'))
        return {'type': 'ir.actions.act_url', 'url': self.web_url, 'target': 'new'}

    def action_preview(self):
        """Abre una ventana con la vista previa incrustada de OneDrive (Graph /preview)."""
        self.ensure_one()
        if self.state != 'done' or not self.onedrive_item_id:
            raise UserError(_('La vista previa solo está disponible para adjuntos ya subidos a OneDrive.'))
        return self._preview_action(self.onedrive_item_id, self.name, self.web_url, sync_id=self.id)

    @api.model
    def _preview_action(self, item_id, name, web_url=False, sync_id=False):
        """Pide a Graph la vista previa de un elemento de OneDrive y devuelve la accion
        que abre el dialogo. Reutilizable (adjuntos sincronizados y documentos OneDrive)."""
        token = self.env['onedrive.service']._get_token()
        message = False
        html = False
        try:
            resp = self._graph('POST', '%s/items/%s/preview' % (self.env['onedrive.settings']._graph_drive_base(), item_id), token, json={})
            if resp.status_code == 200:
                html = self._build_preview_html(resp.json())
                if not html:
                    message = _('OneDrive no devolvió una dirección de vista previa para este archivo.')
            elif resp.status_code in (404, 415, 400):
                message = _('OneDrive no puede previsualizar este tipo de archivo (o ya no existe).')
            else:
                message = _('Error de OneDrive al generar la vista previa: %s %s') % (resp.status_code, resp.text[:200])
        except requests.RequestException as e:
            message = _('No se pudo conectar con OneDrive: %s') % e
        wizard = self.env['onedrive.attachment.preview'].sudo().create({
            'sync_id': sync_id or False,
            'name': name,
            'web_url': web_url,
            'message': message,
            'preview_html': html,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _('Vista previa: %s') % name,
            'res_model': 'onedrive.attachment.preview',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'context': {'dialog_size': 'extra-large'},
        }

    @staticmethod
    def _build_preview_html(data):
        """HTML con un iframe a partir de la respuesta de Graph /preview.

        Graph devuelve ``getUrl`` (se usa como src) o, si no, ``postUrl`` +
        ``postParameters`` (hay que enviarlos por POST dentro del iframe)."""
        style = 'width:100%;height:72vh;border:1px solid #ccc;border-radius:4px;'
        get_url = data.get('getUrl')
        if get_url:
            return ('<div class="o_onedrive_preview"><iframe src="%s" style="%s" allowfullscreen="true"></iframe></div>'
                    % (escape(get_url, quote=True), style))
        post_url = data.get('postUrl')
        if not post_url:
            return False
        params = data.get('postParameters') or ''
        pairs = urllib.parse.parse_qsl(params, keep_blank_values=True) if isinstance(params, str) else list(params.items())
        inputs = ''.join('<input type="hidden" name="%s" value="%s"/>' % (escape(k, quote=True), escape(v, quote=True))
                         for k, v in pairs)
        doc = ('<html><body><form method="post" action="%s">%s</form>'
               '<script>document.forms[0].submit()</script></body></html>' % (escape(post_url, quote=True), inputs))
        return ('<div class="o_onedrive_preview"><iframe srcdoc="%s" style="%s" allowfullscreen="true"></iframe></div>'
                % (escape(doc, quote=True), style))

    def action_retry(self):
        self.filtered(lambda r: r.state in ('error', 'skipped')).write(
            {'state': 'pending', 'attempts': 0, 'last_error': False})

    # ------------------------------------------------------------------
    # Subida de un adjunto
    # ------------------------------------------------------------------
    def _process_one(self, token, settings):
        self.ensure_one()
        att = self.attachment_id
        max_bytes = (settings.attachment_sync_max_mb or 50) * 1024 * 1024
        if att.file_size and att.file_size > max_bytes:
            self.write({'state': 'skipped',
                        'last_error': _('Supera el tamaño máximo (%s MB)') % settings.attachment_sync_max_mb})
            return
        record = self.env[att.res_model].sudo().browse(att.res_id).exists() if att.res_model else None
        if not record:
            self.write({'state': 'skipped', 'last_error': _('El registro ya no existe')})
            return
        raw = att.raw
        if not raw:
            self.write({'state': 'skipped', 'last_error': _('Adjunto vacío')})
            return

        file_name = _sanitize_name(_ensure_extension(att.name, att.mimetype), default='adjunto_%s' % att.id)
        folder_id, cached = self._get_record_folder(token, settings, record)
        try:
            item = self._upload(token, folder_id, file_name, raw)
        except _FolderMissing:
            if not cached:
                raise
            # La carpeta cacheada ya no existe en OneDrive: se recrea y se reintenta una vez.
            self.env['onedrive.folder.map'].sudo().search(
                [('res_model', '=', record._name), ('res_id', '=', record.id)]).unlink()
            folder_id, _cached = self._get_record_folder(token, settings, record)
            item = self._upload(token, folder_id, file_name, raw)

        path = self.env['onedrive.folder.map'].sudo().search(
            [('res_model', '=', record._name), ('res_id', '=', record.id)], limit=1).folder_path
        self.write({
            'state': 'done',
            'onedrive_item_id': item.get('id'),
            'web_url': item.get('webUrl'),
            'onedrive_path': '%s/%s' % (path or '', item.get('name') or file_name),
            'date_synced': fields.Datetime.now(),
            'last_error': False,
            'record_name': record.display_name,
        })

    # ------------------------------------------------------------------
    # Carpetas
    # ------------------------------------------------------------------
    # Carpeta de modelo (nivel intermedio) para los modelos que no son ventas.
    MODEL_FOLDER_LABELS = {
        'res.partner': 'Contactos',
        'account.payment': 'Pagos',
        'purchase.order': 'Compras',
        'stock.picking': 'Albaranes',
    }
    MOVE_TYPE_FOLDER_LABELS = {
        'out_invoice': 'Facturas de cliente',
        'out_refund': 'Facturas de cliente',
        'out_receipt': 'Facturas de cliente',
        'in_invoice': 'Facturas de proveedor',
        'in_refund': 'Facturas de proveedor',
        'in_receipt': 'Facturas de proveedor',
        'entry': 'Asientos',
    }

    @api.model
    def _get_record_folder_segments(self, record):
        """Ruta de carpetas bajo la raiz: [..., carpeta del registro].

        - sale.order: <persona>-<client_id>-<expediente> (o el nombre del pedido).
        - account.move: <Facturas de cliente|Facturas de proveedor|Asientos>/<numero>
        - res.partner: Contactos/<nombre> (<id>)
        - resto: <etiqueta del modelo>/<nombre del registro>
        """
        model = record._name
        if model == 'sale.order':
            person = getattr(record, 'person_under_study_id', False)
            parts = [
                person.name if person else '',
                getattr(record, 'client_id', '') or '',
                getattr(record, 'expedient_number', '') or '',
            ]
            name = '-'.join(str(p).strip() for p in parts if p and str(p).strip())
            return [_sanitize_name(name or record.display_name, default='sale_order_%s' % record.id)]
        if model == 'account.move':
            label = self.MOVE_TYPE_FOLDER_LABELS.get(record.move_type, 'Asientos')
            number = record.name if record.name and record.name != '/' else 'Borrador-%s' % record.id
            return [label, _sanitize_name(number, default='asiento_%s' % record.id)]
        if model == 'res.partner':
            # Los contactos repiten nombre con frecuencia: el id evita que dos compartan carpeta.
            name = '%s (%s)' % (record.display_name or record.name or 'contacto', record.id)
            return [self.MODEL_FOLDER_LABELS[model], _sanitize_name(name, default='contacto_%s' % record.id)]
        label = self.MODEL_FOLDER_LABELS.get(model) or self._get_model_label(model) or record._description or model
        name = record.display_name or '%s_%s' % (model, record.id)
        if model not in self.MODEL_FOLDER_LABELS:
            # Modelo generico: el nombre puede repetirse (tareas, proyectos...), se anade el id.
            name = '%s (%s)' % (name, record.id)
        return [_sanitize_name(label), _sanitize_name(name, default='%s_%s' % (model, record.id))]

    @api.model
    def _get_model_label(self, model):
        """Nombre del modelo en español, fijo (no depende del idioma del usuario)."""
        ir_model = self.env['ir.model'].sudo().with_context(lang='es_ES')._get(model)
        return ir_model.name if ir_model else None

    @api.model
    def _get_portfolio_segments(self, record):
        """Carpetas de cartera bajo la raiz: [Unidad técnica, Carteras, <cartera>[, <subcartera>]].

        Los expedientes (sale.order) usan la regla ``onedrive.folder.rule`` de su "Sub cartera"
        o, si no tiene, de su cliente (por ejemplo CAIXA o CERBERUS/APPLE). Todo lo demas, incluidos los registros que no
        son expedientes, va a la carpeta GENERAL.
        """
        Settings = self.env['onedrive.settings']
        segments = list(Settings.PORTFOLIO_BASE_FOLDERS)
        portfolio = []
        if record._name == 'sale.order':
            # Primero la "Sub cartera" del expediente; si esta vacia (la mayoria de los
            # expedientes antiguos), el cliente, que es el contacto "Solvia, Caixa" / "Solvia, BBVA".
            for partner in (getattr(record, 'sub_cartera_id', False), getattr(record, 'partner_id', False)):
                rule = partner and self.env['onedrive.folder.rule'].sudo().search(
                    [('sub_cartera_id', '=', partner.id)], limit=1)
                if rule:
                    portfolio = rule.get_segments()
                    break
        return segments + [_sanitize_name(s) for s in (portfolio or [Settings.DEFAULT_PORTFOLIO_FOLDER])]

    @api.model
    def _get_parent_segments(self, settings, record):
        """Ruta (desde la carpeta base) de la carpeta que contiene la carpeta del registro."""
        return ([_sanitize_name(s) for s in settings._get_root_segments()]
                + self._get_portfolio_segments(record))

    def _ensure_path(self, token, segments):
        """Crea (si faltan) las carpetas de ``segments`` y devuelve el id de la ultima."""
        parent_id = None
        for segment in segments:
            parent_id = self._ensure_folder(token, segment, parent_id)
        return parent_id

    def _get_record_folder(self, token, settings, record):
        """Devuelve (id_carpeta, desde_cache). Renombra la carpeta si el registro cambio de nombre
        y la mueve si su cartera cambio."""
        FolderMap = self.env['onedrive.folder.map'].sudo()
        record_segments = self._get_record_folder_segments(record)
        parent_segments = self._get_parent_segments(settings, record) + record_segments[:-1]
        expected_path = '/'.join(parent_segments + record_segments[-1:])
        mapped = FolderMap.search([('res_model', '=', record._name), ('res_id', '=', record.id)], limit=1)
        if mapped:
            current_name = (mapped.folder_path or '').rsplit('/', 1)[-1]
            if current_name != record_segments[-1]:
                self._rename_folder(token, mapped, record_segments[-1])
            current_parent = (mapped.folder_path or '').rpartition('/')[0]
            if current_parent != '/'.join(parent_segments):
                self._move_folder(token, mapped, parent_segments)
            return mapped.folder_item_id, True
        folder_id = self._ensure_path(token, parent_segments + record_segments[-1:])
        FolderMap.create({
            'res_model': record._name,
            'res_id': record.id,
            'folder_item_id': folder_id,
            'folder_path': expected_path,
        })
        return folder_id, False

    def _move_folder(self, token, mapped, parent_segments):
        """Mueve la carpeta de un registro a otra carpeta (p. ej. al cambiar su sub cartera).
        Si falla se deja donde estaba y se sigue."""
        try:
            new_parent_id = self._ensure_path(token, parent_segments)
            resp = self._graph('PATCH', '%s/items/%s' % (
                self.env['onedrive.settings']._graph_drive_base(), mapped.folder_item_id), token, json={
                    'parentReference': {'id': new_parent_id},
                    '@microsoft.graph.conflictBehavior': 'fail'})
            if resp.status_code == 200:
                name = (mapped.folder_path or '').rsplit('/', 1)[-1]
                mapped.folder_path = '/'.join(parent_segments + [name])
            else:
                _logger.warning('[OneDrive adjuntos] no se pudo mover la carpeta a "%s": %s %s',
                                '/'.join(parent_segments), resp.status_code, resp.text[:200])
        except Exception as e:  # noqa: BLE001
            _logger.warning('[OneDrive adjuntos] error moviendo carpeta a "%s": %s',
                            '/'.join(parent_segments), e)

    def _rename_folder(self, token, mapped, new_name):
        """Renombra la carpeta de un registro (p. ej. factura: Borrador-12 -> INV/2026/0001).
        Si falla (nombre ya usado, permisos...) se deja el nombre antiguo y se sigue."""
        try:
            resp = self._graph('PATCH', '%s/items/%s' % (self.env['onedrive.settings']._graph_drive_base(), mapped.folder_item_id), token, json={
                'name': new_name, '@microsoft.graph.conflictBehavior': 'fail'})
            if resp.status_code == 200:
                parent_path = (mapped.folder_path or '').rsplit('/', 1)[0]
                mapped.folder_path = '%s/%s' % (parent_path, new_name) if parent_path else new_name
            else:
                _logger.warning('[OneDrive adjuntos] no se pudo renombrar la carpeta a "%s": %s %s',
                                new_name, resp.status_code, resp.text[:200])
        except Exception as e:  # noqa: BLE001
            _logger.warning('[OneDrive adjuntos] error renombrando carpeta a "%s": %s', new_name, e)

    # ------------------------------------------------------------------
    # Llamadas a Microsoft Graph
    # ------------------------------------------------------------------
    @staticmethod
    def _graph(method, url, token, **kwargs):
        headers = kwargs.pop('headers', {})
        headers['Authorization'] = 'Bearer %s' % token
        kwargs.setdefault('timeout', 60)
        return requests.request(method, url, headers=headers, **kwargs)

    def _item_base(self, parent_id):
        base, root = self.env['onedrive.settings']._graph_drive()
        return '%s/%s' % (base, 'items/%s' % parent_id if parent_id else root)

    def _ensure_folder(self, token, name, parent_id):
        base = self._item_base(parent_id)
        path_url = '%s:/%s' % (base, urllib.parse.quote(name, safe=''))
        resp = self._graph('GET', path_url, token)
        if resp.status_code == 200:
            item = resp.json()
            if item.get('folder') is None:
                raise UserError(_('En OneDrive existe un archivo (no carpeta) llamado "%s"') % name)
            return item['id']
        if resp.status_code != 404:
            raise UserError(_('Error consultando carpeta "%s": %s %s') % (name, resp.status_code, resp.text[:300]))
        resp = self._graph('POST', '%s/children' % base, token, json={
            'name': name, 'folder': {}, '@microsoft.graph.conflictBehavior': 'fail'})
        if resp.status_code in (200, 201):
            return resp.json()['id']
        if resp.status_code == 409:  # otra ejecucion la creo entre medias
            resp = self._graph('GET', path_url, token)
            if resp.status_code == 200:
                return resp.json()['id']
        raise UserError(_('No se pudo crear la carpeta "%s": %s %s') % (name, resp.status_code, resp.text[:300]))

    def _upload(self, token, folder_id, file_name, raw):
        quoted = urllib.parse.quote(file_name, safe='')
        item_path = '%s/items/%s:/%s' % (self.env['onedrive.settings']._graph_drive_base(), folder_id, quoted)

        # Idempotencia: si un intento anterior subio el archivo pero se corto antes
        # de guardar el resultado, se adopta el existente (mismo nombre y tamaño).
        resp = self._graph('GET', item_path, token)
        if resp.status_code == 200:
            item = resp.json()
            if item.get('file') is not None and item.get('size') == len(raw):
                return item

        if len(raw) <= SIMPLE_UPLOAD_LIMIT:
            resp = self._graph(
                'PUT', '%s:/content?@microsoft.graph.conflictBehavior=rename' % item_path, token,
                data=raw, headers={'Content-Type': 'application/octet-stream'})
            if resp.status_code in (200, 201):
                return resp.json()
            if resp.status_code == 404:
                raise _FolderMissing()
            raise UserError(_('Error subiendo "%s": %s %s') % (file_name, resp.status_code, resp.text[:300]))
        return self._upload_large(token, item_path, file_name, raw)

    def _upload_large(self, token, item_path, file_name, raw):
        """Sesion de subida por trozos (archivos > 4 MB)."""
        resp = self._graph('POST', '%s:/createUploadSession' % item_path, token, json={
            'item': {'@microsoft.graph.conflictBehavior': 'rename', 'name': file_name}})
        if resp.status_code == 404:
            raise _FolderMissing()
        if resp.status_code != 200:
            raise UserError(_('No se pudo abrir la sesión de subida de "%s": %s %s')
                            % (file_name, resp.status_code, resp.text[:300]))
        upload_url = resp.json()['uploadUrl']
        total = len(raw)
        start = 0
        while start < total:
            chunk = raw[start:start + CHUNK_SIZE]
            end = start + len(chunk) - 1
            # La uploadUrl esta pre-autenticada: no se envia Authorization.
            resp = requests.put(upload_url, data=chunk, timeout=300, headers={
                'Content-Length': str(len(chunk)),
                'Content-Range': 'bytes %s-%s/%s' % (start, end, total),
            })
            if resp.status_code in (200, 201):
                return resp.json()
            if resp.status_code != 202:
                try:
                    requests.delete(upload_url, timeout=30)
                except Exception:
                    pass
                raise UserError(_('Error subiendo "%s" (bytes %s-%s): %s %s')
                                % (file_name, start, end, resp.status_code, resp.text[:300]))
            start = end + 1
        raise UserError(_('La subida de "%s" terminó sin confirmación de OneDrive') % file_name)


class OneDriveAttachmentPreview(models.TransientModel):
    _name = 'onedrive.attachment.preview'
    _description = 'Vista previa de un adjunto en OneDrive'

    sync_id = fields.Many2one('onedrive.attachment.sync', ondelete='cascade')
    name = fields.Char('Archivo', readonly=True)
    web_url = fields.Char('Enlace OneDrive', readonly=True)
    message = fields.Char('Aviso', readonly=True)
    preview_html = fields.Html('Vista previa', readonly=True, sanitize=False)


class _FolderMissing(Exception):
    """La carpeta destino no existe (borrada en OneDrive)."""
