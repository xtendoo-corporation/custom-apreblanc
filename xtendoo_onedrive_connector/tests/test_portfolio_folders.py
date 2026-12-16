# -*- coding: utf-8 -*-
import base64
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from .test_document_upload import DOC, _FakeGraph

SYNC = 'odoo.addons.xtendoo_onedrive_connector.models.onedrive_attachment_sync.OneDriveAttachmentSync'


class _GraphTree:
    """Graph simulado con arbol de carpetas: resuelve GET por ruta, POST de carpetas y PATCH."""

    def __init__(self):
        self.items = {}      # id -> {'name', 'parent'}
        self.patches = []

    def _find(self, name, parent):
        for iid, it in self.items.items():
            if it['name'] == name and it['parent'] == parent:
                return iid

    def request(self, method, url, token, **kw):
        import urllib.parse
        resp = SimpleNamespace(status_code=200, text='', json=lambda: {})
        base = url.split('/drives/DRV/', 1)[1] if '/drives/DRV/' in url else url
        parent = None
        if base.startswith('items/'):
            parent = base.split('/')[1].split(':')[0]
            if parent == 'ROOT':
                parent = None
        if method == 'GET':
            name = urllib.parse.unquote(base.split(':/', 1)[1])
            iid = self._find(name, parent)
            if not iid:
                return SimpleNamespace(status_code=404, text='nf', json=lambda: {})
            return SimpleNamespace(status_code=200, text='', json=lambda: {'id': iid, 'folder': {}})
        if method == 'POST':
            name = kw['json']['name']
            iid = 'F%d' % (len(self.items) + 1)
            self.items[iid] = {'name': name, 'parent': parent}
            return SimpleNamespace(status_code=201, text='', json=lambda: {'id': iid})
        if method == 'PATCH':
            iid = base.split('/')[1]
            self.patches.append((iid, kw['json']))
            if 'parentReference' in kw['json']:
                self.items[iid]['parent'] = kw['json']['parentReference']['id']
            return SimpleNamespace(status_code=200, text='', json=lambda: {})

    def path(self, iid):
        parts = []
        while iid:
            parts.append(self.items[iid]['name'])
            iid = self.items[iid]['parent']
        return '/'.join(reversed(parts))


@tagged('post_install', '-at_install')
class TestPortfolioFolders(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['onedrive.settings'].search([]).unlink()
        cls.settings = cls.env['onedrive.settings'].create({
            'onedrive_client_id': 'cid', 'onedrive_client_secret': 'sec',
            'onedrive_tenant_id': 'tid', 'onedrive_redirect_uri': 'http://x/cb',
            'onedrive_drive_id': 'DRV', 'onedrive_root_item_id': 'ROOT', 'onedrive_root_path': False,
        })
        cls.Sync = cls.env['onedrive.attachment.sync']
        Partner = cls.env['res.partner']
        cls.caixa = Partner.create({'name': 'Caixa'})
        cls.apple = Partner.create({'name': 'Apple'})
        cls.otra = Partner.create({'name': 'Otra'})
        Rule = cls.env['onedrive.folder.rule']
        Rule.create({'sub_cartera_id': cls.caixa.id, 'folder_path': 'CAIXA'})
        Rule.create({'sub_cartera_id': cls.apple.id, 'folder_path': 'CERBERUS / APPLE'})

    def _sale(self, sub_cartera=False, rec_id=1, partner=False):
        return SimpleNamespace(
            _name='sale.order', id=rec_id, display_name='S%05d' % rec_id, sub_cartera_id=sub_cartera, partner_id=partner,
            person_under_study_id=SimpleNamespace(name='Tamara Bayona'),
            client_id='P-420835', expedient_number='C2-04629-0001')

    def test_segments_by_sub_cartera(self):
        seg = self.Sync._get_portfolio_segments
        self.assertEqual(seg(self._sale(self.caixa)), ['Unidad técnica', 'Carteras', 'CAIXA'])
        self.assertEqual(seg(self._sale(self.apple)), ['Unidad técnica', 'Carteras', 'CERBERUS', 'APPLE'])

    def test_general_without_rule_or_sub_cartera(self):
        seg = self.Sync._get_portfolio_segments
        general = ['Unidad técnica', 'Carteras', 'GENERAL']
        self.assertEqual(seg(self._sale(self.otra)), general)
        self.assertEqual(seg(self._sale(False)), general)

    def test_client_is_used_when_sub_cartera_is_empty(self):
        seg = self.Sync._get_portfolio_segments
        self.assertEqual(seg(self._sale(False, partner=self.caixa)), ['Unidad técnica', 'Carteras', 'CAIXA'])
        # La sub cartera manda sobre el cliente.
        self.assertEqual(seg(self._sale(self.apple, partner=self.caixa)),
                         ['Unidad técnica', 'Carteras', 'CERBERUS', 'APPLE'])
        self.assertEqual(seg(self._sale(False, partner=self.otra)), ['Unidad técnica', 'Carteras', 'GENERAL'])

    def test_non_expedients_go_to_general(self):
        partner = SimpleNamespace(_name='res.partner', id=5, display_name='Juan', name='Juan',
                                  sub_cartera_id=self.caixa)
        self.assertEqual(self.Sync._get_portfolio_segments(partner),
                         ['Unidad técnica', 'Carteras', 'GENERAL'])

    def test_rule_is_unique_per_sub_cartera(self):
        from psycopg2 import IntegrityError
        from odoo.tools import mute_logger
        with self.assertRaises(IntegrityError), mute_logger('odoo.sql_db'), self.cr.savepoint():
            self.env['onedrive.folder.rule'].create({'sub_cartera_id': self.caixa.id, 'folder_path': 'X'})

    def test_record_folder_tree_and_move_when_cartera_changes(self):
        graph = _GraphTree()
        sale = self._sale(self.otra, rec_id=77)
        with patch(SYNC + '._graph', side_effect=lambda m, u, t, **kw: graph.request(m, u, t, **kw)):
            folder_id, cached = self.Sync._get_record_folder('tok', self.settings, sale)
            self.assertFalse(cached)
            self.assertEqual(graph.path(folder_id),
                             'Unidad técnica/Carteras/GENERAL/Tamara Bayona-P-420835-C2-04629-0001')
            # El expediente pasa a CAIXA: se mueve la carpeta existente, no se crea otra.
            sale.sub_cartera_id = self.caixa
            moved_id, cached = self.Sync._get_record_folder('tok', self.settings, sale)
        self.assertTrue(cached)
        self.assertEqual(moved_id, folder_id)
        self.assertEqual(graph.path(folder_id), 'Unidad técnica/Carteras/CAIXA/Tamara Bayona-P-420835-C2-04629-0001')
        mapped = self.env['onedrive.folder.map'].search([('res_model', '=', 'sale.order'), ('res_id', '=', 77)])
        self.assertEqual(mapped.folder_path, 'Unidad técnica/Carteras/CAIXA/Tamara Bayona-P-420835-C2-04629-0001')

    def test_move_failure_keeps_folder(self):
        graph = _GraphTree()
        sale = self._sale(self.otra, rec_id=78)

        def fake(method, url, token, **kw):
            if method == 'PATCH':
                return SimpleNamespace(status_code=409, text='conflict', json=lambda: {})
            return graph.request(method, url, token, **kw)
        with patch(SYNC + '._graph', side_effect=fake):
            folder_id, _c = self.Sync._get_record_folder('tok', self.settings, sale)
            sale.sub_cartera_id = self.caixa
            again, cached = self.Sync._get_record_folder('tok', self.settings, sale)
        self.assertEqual(again, folder_id)
        self.assertTrue(cached)

    def test_manual_upload_goes_to_same_path_as_chatter(self):
        if 'sale.order' not in self.env or 'sub_cartera_id' not in self.env['sale.order']:
            self.skipTest('apreblanc_sale_order_expedient no instalado')
        sale = self.env['sale.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'Cliente'}).id,
            'sub_cartera_id': self.apple.id})
        graph = _FakeGraph()
        raw = base64.b64encode(b'%PDF-1.4 x')
        with patch(DOC + '.requests.get', graph.get), patch(DOC + '.requests.post', graph.post), \
                patch(DOC + '.requests.put', graph.put), \
                patch('odoo.addons.xtendoo_onedrive_connector.models.onedrive_service.'
                      'OneDriveService._get_token', return_value='tok'):
            doc = self.env['onedrive.document'].with_context(
                mail_create_nolog=True, params={'model': 'sale.order', 'id': sale.id}
            ).create({'name': 'a.pdf', 'file_data': raw})
        expected = self.Sync._get_parent_segments(self.settings, sale) + self.Sync._get_record_folder_segments(sale)
        self.assertEqual(graph.created_folders, expected)
        self.assertEqual(graph.created_folders[:4], ['Unidad técnica', 'Carteras', 'CERBERUS', 'APPLE'])
        self.assertTrue(doc.onedrive_id)

    def test_manual_upload_without_sale_goes_to_general_sin_expediente(self):
        graph = _FakeGraph()
        raw = base64.b64encode(b'%PDF-1.4 x')
        with patch(DOC + '.requests.get', graph.get), patch(DOC + '.requests.post', graph.post), \
                patch(DOC + '.requests.put', graph.put), \
                patch('odoo.addons.xtendoo_onedrive_connector.models.onedrive_service.'
                      'OneDriveService._get_token', return_value='tok'):
            doc = self.env['onedrive.document'].with_context(mail_create_nolog=True).create(
                {'name': 'b.pdf', 'file_data': raw})
        self.assertEqual(graph.created_folders, ['Unidad técnica', 'Carteras', 'GENERAL', 'Sin expediente'])
        self.assertTrue(doc.onedrive_id)

    def test_manual_upload_reuses_existing_folders_case_insensitive(self):
        """SharePoint no distingue mayúsculas: 'Unidad técnica' y 'unidad técnica' son la misma carpeta."""
        graph = _FakeGraph()
        existing = {'unidad técnica': 'F-exist'}

        def get(url, **kw):
            import urllib.parse
            if ':/' in url:
                name = urllib.parse.unquote(url.rsplit(':/', 1)[1]).lower()
                if name in existing:
                    return SimpleNamespace(status_code=200, text='', json=lambda: {'id': existing[name], 'folder': {}})
                return SimpleNamespace(status_code=404, text='', json=lambda: {})
            return graph.get(url, **kw)
        raw = base64.b64encode(b'%PDF-1.4 x')
        with patch(DOC + '.requests.get', get), patch(DOC + '.requests.post', graph.post), \
                patch(DOC + '.requests.put', graph.put), \
                patch('odoo.addons.xtendoo_onedrive_connector.models.onedrive_service.'
                      'OneDriveService._get_token', return_value='tok'):
            self.env['onedrive.document'].with_context(mail_create_nolog=True).create(
                {'name': 'c.pdf', 'file_data': raw})
        # 'Unidad técnica' ya existía (en minúsculas): no se vuelve a crear ni se duplica.
        self.assertNotIn('Unidad técnica', graph.created_folders)
        self.assertEqual(graph.created_folders, ['Carteras', 'GENERAL', 'Sin expediente'])
