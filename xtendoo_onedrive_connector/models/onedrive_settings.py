from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
import base64
import urllib.parse

import requests

class OneDriveSettings(models.Model):
    _name = 'onedrive.settings'
    _description = 'Configuración de OneDrive'
    _rec_name = 'onedrive_client_id'

    onedrive_client_id = fields.Char('Client ID', required=True)
    onedrive_client_secret = fields.Char('Client Secret', required=True)
    onedrive_tenant_id = fields.Char('Tenant ID', required=True)
    onedrive_redirect_uri = fields.Char('Redirect URI', required=True)
    onedrive_refresh_token = fields.Char('Refresh Token')
    onedrive_sync_folder = fields.Char('ID de Carpeta a Sincronizar', help='ID de la carpeta de OneDrive que quieres sincronizar. Déjalo en blanco para sincronizar la carpeta raíz.')
    onedrive_sync_folder_name = fields.Char('Nombre de Carpeta', help='Nombre legible de la carpeta de OneDrive configurada para sincronización.', readonly=True)

    onedrive_sharepoint_url = fields.Char(
        'URL de la carpeta de SharePoint',
        help='Dirección (copiada del navegador) de la carpeta de SharePoint/OneDrive de empresa donde '
             'se guardan los documentos. Déjalo vacío para usar el OneDrive personal del usuario. '
             'Tras escribirla, pulsa "Detectar carpeta".')
    onedrive_drive_id = fields.Char('ID de biblioteca (drive)', readonly=True)
    onedrive_root_item_id = fields.Char('ID de la carpeta base', readonly=True)
    onedrive_root_item_name = fields.Char('Carpeta base detectada', readonly=True)

    onedrive_root_path = fields.Char(
        'Ruta raíz de documentos', default='Apreblanc documentación/Apreblanc proyecto',
        help='Carpetas (separadas por "/") donde se guarda todo, dentro de la carpeta de SharePoint '
             'detectada (o en la raíz del OneDrive personal si no hay ninguna). Dentro se crea '
             '"Unidad técnica / Carteras / <cartera>" y, dentro de la cartera, la carpeta de cada '
             'expediente. La cartera sale de las reglas "Carpetas por cartera"; lo que no tenga '
             'regla va a GENERAL.')

    # Estructura fija bajo la ruta raiz: Unidad técnica / Carteras / <cartera> / <registro>.
    PORTFOLIO_BASE_FOLDERS = ('Unidad técnica', 'Carteras')
    DEFAULT_PORTFOLIO_FOLDER = 'GENERAL'

    def _get_root_segments(self):
        """Segmentos de la ruta raíz configurada (sin vacíos ni espacios sobrantes)."""
        path = (self.onedrive_root_path or '').replace('\\', '/')
        segments = [s.strip() for s in path.split('/') if s.strip()]
        if segments or self.onedrive_root_item_id:
            # Con carpeta de SharePoint detectada la ruta raíz puede quedar vacía:
            # la estructura cuelga directamente de esa carpeta.
            return segments
        return ['Apreblanc documentación', 'Apreblanc proyecto']

    @api.model
    def _graph_drive(self):
        """(base_url, root_ref) de Graph: la biblioteca configurada o el OneDrive personal.

        - base_url: .../drives/<id>  (SharePoint)  o  .../me/drive
        - root_ref: 'items/<id>' (carpeta base de SharePoint) o 'root'
        """
        settings = self.search([], limit=1)
        if settings.onedrive_drive_id:
            base = 'https://graph.microsoft.com/v1.0/drives/%s' % settings.onedrive_drive_id
            root = 'items/%s' % settings.onedrive_root_item_id if settings.onedrive_root_item_id else 'root'
            return base, root
        return 'https://graph.microsoft.com/v1.0/me/drive', 'root'

    @api.model
    def _graph_drive_base(self):
        return self._graph_drive()[0]

    @api.model
    def _graph_root_children_url(self):
        base, root = self._graph_drive()
        return '%s/%s/children' % (base, root)

    @staticmethod
    def _encode_share_url(url):
        encoded = base64.urlsafe_b64encode(url.encode()).decode().rstrip('=')
        return 'u!%s' % encoded

    def write(self, vals):
        res = super().write(vals)
        if 'onedrive_drive_id' in vals or 'onedrive_root_item_id' in vals:
            # Los ids de carpeta cacheados pertenecen a la biblioteca anterior.
            self.env['onedrive.folder.map'].sudo().search([]).unlink()
        return res

    def action_detect_sharepoint_folder(self):
        """Resuelve la URL pegada a (biblioteca, carpeta) con la API de enlaces de Graph."""
        self.ensure_one()
        url = (self.onedrive_sharepoint_url or '').strip()
        if not url:
            self.write({'onedrive_drive_id': False, 'onedrive_root_item_id': False,
                        'onedrive_root_item_name': False})
            return self._notify(_('Se usará el OneDrive personal del usuario.'), 'info')
        token = self.env['onedrive.service']._get_token()
        resp = requests.get(
            'https://graph.microsoft.com/v1.0/shares/%s/driveItem?$select=id,name,folder,parentReference'
            % self._encode_share_url(url),
            headers={'Authorization': 'Bearer %s' % token}, timeout=30)
        if resp.status_code != 200:
            raise UserError(_('No se pudo acceder a esa carpeta (%s). Comprueba la URL y que el usuario '
                              'autorizado tiene permiso sobre ella.\n%s') % (resp.status_code, resp.text[:300]))
        item = resp.json()
        drive_id = (item.get('parentReference') or {}).get('driveId')
        if not drive_id or item.get('folder') is None:
            raise UserError(_('La URL no corresponde a una carpeta de una biblioteca de documentos.'))
        self.write({'onedrive_drive_id': drive_id, 'onedrive_root_item_id': item['id'],
                    'onedrive_root_item_name': item.get('name')})
        return self._notify(_('Carpeta detectada: %s') % item.get('name'), 'success')

    @api.model
    def _notify(self, message, kind):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'OneDrive / SharePoint', 'message': message, 'type': kind},
        }

    onedrive_max_depth = fields.Integer(
        'Profundidad máxima', default=5,
        help='Niveles de subcarpetas que explora la sincronización (1-20). '
             'Más niveles = sincronización más larga.')

    attachment_sync_enabled = fields.Boolean(
        'Subir adjuntos del chatter a OneDrive', default=False,
        help='Si está activo, los adjuntos de los modelos indicados se copian a OneDrive '
             'en segundo plano. Odoo conserva siempre el archivo original.')
    attachment_sync_models = fields.Char(
        'Modelos a sincronizar', default='sale.order,account.move,account.payment,purchase.order,stock.picking,res.partner',
        help='Nombres técnicos de modelo separados por comas (por ejemplo: sale.order,account.move). '
             'Usa * para sincronizar los adjuntos de todos los modelos de negocio '
             '(se excluyen los técnicos: ir.*, mail.*, discuss.*, website.*, etc.).')
    attachment_sync_max_mb = fields.Integer(
        'Tamaño máximo por adjunto (MB)', default=50,
        help='Los adjuntos mayores se omiten (consumen memoria al subirse).')

    # Modelos tecnicos que nunca se sincronizan en modo "todos" (*).
    ATTACHMENT_SYNC_EXCLUDED_PREFIXES = (
        'ir.', 'mail.', 'discuss.', 'bus.', 'base.', 'web.', 'web_editor.', 'website.',
        'queue.', 'onedrive.', 'res.users.log', 'res.config', 'base_import.',
    )

    def _get_attachment_sync_models(self):
        """Nombres de modelo configurados (sin '*'), solo los que existen."""
        self.ensure_one()
        models_ = {m.strip() for m in (self.attachment_sync_models or '').split(',') if m.strip()}
        return {m for m in models_ if m == '*' or m in self.env.registry}

    def _attachment_model_allowed(self, res_model):
        """True si los adjuntos de ``res_model`` deben subirse a OneDrive."""
        self.ensure_one()
        if not res_model or res_model not in self.env.registry:
            return False
        configured = self._get_attachment_sync_models()
        if res_model in configured:
            return True
        if '*' not in configured:
            return False
        model = self.env.registry[res_model]
        if model._transient or model._abstract:
            return False
        return not res_model.startswith(self.ATTACHMENT_SYNC_EXCLUDED_PREFIXES)

    def action_process_attachment_sync(self):
        """Procesa ahora la cola de adjuntos pendientes (sin esperar al cron)."""
        stats = self.env['onedrive.attachment.sync']._cron_process_pending()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Adjuntos OneDrive',
                'message': 'Procesados: %(processed)s · subidos: %(done)s · con error: %(failed)s' % stats,
                'type': 'success' if not stats['failed'] else 'warning',
            },
        }

    @api.constrains('onedrive_max_depth')
    def _check_onedrive_max_depth(self):
        for rec in self:
            if not 1 <= rec.onedrive_max_depth <= 20:
                raise ValidationError('La profundidad máxima debe estar entre 1 y 20.')

    def get_auth_url(self):
        # Usar tenant específico en lugar del endpoint común
        if not (self.onedrive_client_id and self.onedrive_redirect_uri and self.onedrive_tenant_id):
            return False

        base_url = f"https://login.microsoftonline.com/{self.onedrive_tenant_id}/oauth2/v2.0/authorize"

        # Definir scopes para OneDrive Personal y Business (más compatible)
        scopes = "openid offline_access Files.ReadWrite.All"
        encoded_scopes = urllib.parse.quote(scopes)
        encoded_redirect_uri = urllib.parse.quote(self.onedrive_redirect_uri)

        params = (
            f"client_id={self.onedrive_client_id}"
            f"&response_type=code"
            f"&redirect_uri={encoded_redirect_uri}"
            f"&response_mode=query"
            f"&scope={encoded_scopes}"
            f"&state=odoo_onedrive"
        )
        return base_url + "?" + params

    def action_get_onedrive_auth_url(self):
        url = self.get_auth_url()
        if url:
            return {
                'type': 'ir.actions.act_url',
                'url': url,
                'target': 'new',
            }
        else:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Faltan datos',
                    'message': 'Debes rellenar Client ID, Tenant ID y Redirect URI.',
                    'type': 'warning',
                }
            }
