from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

SETTINGS = 'odoo.addons.xtendoo_onedrive_connector.models.onedrive_settings'


@tagged('post_install', '-at_install')
class TestSharepointDrive(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['onedrive.settings'].search([]).unlink()
        cls.settings = cls.env['onedrive.settings'].create({
            'onedrive_client_id': 'cid', 'onedrive_client_secret': 'sec',
            'onedrive_tenant_id': 'tid', 'onedrive_redirect_uri': 'http://x/cb',
        })
        cls.Sync = cls.env['onedrive.attachment.sync']

    def test_personal_onedrive_by_default(self):
        base, root = self.env['onedrive.settings']._graph_drive()
        self.assertEqual(base, 'https://graph.microsoft.com/v1.0/me/drive')
        self.assertEqual(root, 'root')
        self.assertEqual(self.Sync._item_base(False), base + '/root')
        self.assertEqual(self.Sync._item_base('ABC'), base + '/items/ABC')
        self.assertEqual(self.settings._get_root_segments(),
                         ['Apreblanc documentación', 'Apreblanc proyecto'])

    def test_sharepoint_drive_and_root_folder(self):
        self.settings.write({'onedrive_drive_id': 'DRV', 'onedrive_root_item_id': 'ROOT1',
                             'onedrive_root_path': False})
        base, root = self.env['onedrive.settings']._graph_drive()
        self.assertEqual(base, 'https://graph.microsoft.com/v1.0/drives/DRV')
        self.assertEqual(self.Sync._item_base(False), base + '/items/ROOT1')
        self.assertEqual(self.Sync._item_base('ABC'), base + '/items/ABC')
        self.assertEqual(self.env['onedrive.settings']._graph_root_children_url(),
                         base + '/items/ROOT1/children')
        # Ruta raíz vacía: la estructura cuelga directamente de la carpeta de SharePoint.
        self.assertEqual(self.settings._get_root_segments(), [])

    def test_changing_drive_forgets_cached_folders(self):
        self.env['onedrive.folder.map'].create({
            'res_model': 'sale.order', 'res_id': 1, 'folder_item_id': 'OLD', 'folder_path': 'x'})
        self.settings.write({'onedrive_drive_id': 'DRV', 'onedrive_root_item_id': 'ROOT1'})
        self.assertFalse(self.env['onedrive.folder.map'].search([]))

    def test_detect_folder_from_url(self):
        self.settings.onedrive_sharepoint_url = 'https://x.sharepoint.com/sites/a/Docs/Apreblanc'
        resp = MagicMock(status_code=200)
        resp.json.return_value = {'id': 'ITEM1', 'name': 'Apreblanc - Documentos', 'folder': {},
                                  'parentReference': {'driveId': 'DRV9'}}
        with patch.object(type(self.env['onedrive.service']), '_get_token', return_value='tok'), \
                patch('%s.requests.get' % SETTINGS, return_value=resp) as get:
            self.settings.action_detect_sharepoint_folder()
        self.assertTrue(get.call_args[0][0].startswith('https://graph.microsoft.com/v1.0/shares/u!'))
        self.assertEqual(self.settings.onedrive_drive_id, 'DRV9')
        self.assertEqual(self.settings.onedrive_root_item_id, 'ITEM1')
        self.assertEqual(self.settings.onedrive_root_item_name, 'Apreblanc - Documentos')

    def test_detect_folder_rejects_files(self):
        self.settings.onedrive_sharepoint_url = 'https://x.sharepoint.com/sites/a/Docs/file.pdf'
        resp = MagicMock(status_code=200)
        resp.json.return_value = {'id': 'F1', 'name': 'file.pdf', 'file': {},
                                  'parentReference': {'driveId': 'DRV9'}}
        with patch.object(type(self.env['onedrive.service']), '_get_token', return_value='tok'), \
                patch('%s.requests.get' % SETTINGS, return_value=resp), \
                self.assertRaises(UserError):
            self.settings.action_detect_sharepoint_folder()

    def test_empty_url_returns_to_personal_onedrive(self):
        self.settings.write({'onedrive_drive_id': 'DRV', 'onedrive_root_item_id': 'R'})
        self.settings.onedrive_sharepoint_url = False
        self.settings.action_detect_sharepoint_folder()
        self.assertFalse(self.settings.onedrive_drive_id)
        self.assertEqual(self.env['onedrive.settings']._graph_drive()[0],
                         'https://graph.microsoft.com/v1.0/me/drive')

    def test_manual_upload_uses_same_expedient_folder_as_attachments(self):
        from types import SimpleNamespace
        sale = SimpleNamespace(
            _name='sale.order', id=1, display_name='S00001',
            person_under_study_id=SimpleNamespace(name='Tamara Bayona'),
            client_id='P-420835', expedient_number='C2-04629-0001')
        expected = 'Tamara Bayona-P-420835-C2-04629-0001'
        self.assertEqual(self.Sync._get_record_folder_segments(sale), [expected])
        self.assertEqual(self.env['onedrive.document']._expedient_folder_name(sale), expected)
