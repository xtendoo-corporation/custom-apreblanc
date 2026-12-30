# -*- coding: utf-8 -*-
import base64
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.xtendoo_onedrive_connector.models.onedrive_document import NO_SALE_FOLDER

DOC = 'odoo.addons.xtendoo_onedrive_connector.models.onedrive_document'


class _Resp:
    def __init__(self, code, data=None):
        self.status_code, self._data, self.text = code, data or {}, str(data or {})

    def json(self):
        return self._data


class _FakeGraph:
    """Graph simulado: registra carpetas creadas y subidas."""

    def __init__(self):
        self.created_folders, self.puts = [], []

    def get(self, url, **kw):
        if ':/' in url:   # consulta de carpeta por ruta: no existe
            return _Resp(404, {})
        return _Resp(200, {'value': []})

    def post(self, url, json=None, **kw):
        self.created_folders.append(json['name'])
        return _Resp(201, {'id': 'F-' + json['name'], 'name': json['name']})

    def put(self, url, data=None, **kw):
        self.puts.append(url)
        return _Resp(201, {'id': 'ITEM-%d' % len(self.puts), 'name': 'x', 'size': len(data),
                           'webUrl': 'https://onedrive.example/x',
                           '@microsoft.graph.downloadUrl': 'https://dl.example/x'})


@tagged('post_install', '-at_install')
class TestDocumentUpload(TransactionCase):

    def _doc(self, **vals):
        vals.setdefault('name', 'prueba.pdf')
        return self.env['onedrive.document'].with_context(mail_create_nolog=True).create(vals)

    def _patched(self, graph):
        return (patch(DOC + '.requests.get', graph.get), patch(DOC + '.requests.post', graph.post),
                patch(DOC + '.requests.put', graph.put),
                patch('odoo.addons.xtendoo_onedrive_connector.models.onedrive_service.'
                      'OneDriveService._get_token', return_value='tok'))

    def test_sale_name_without_context_is_generic(self):
        doc = self.env['onedrive.document'].new({'name': 'a.pdf'})
        self.assertEqual(doc._get_sale_name(), NO_SALE_FOLDER)

    def test_sale_name_unknown_context_sale_is_generic(self):
        doc = self.env['onedrive.document'].with_context(
            params={'model': 'sale.order', 'id': 999999999}).new({'name': 'a.pdf'})
        self.assertEqual(doc._get_sale_name(), NO_SALE_FOLDER)

    def test_sale_name_ignores_users_recent_sale(self):
        """Que el usuario tenga ventas recientes NO debe decidir la carpeta."""
        if 'sale.order' not in self.env:
            self.skipTest('sale no instalado')
        partner = self.env['res.partner'].create({'name': 'Cliente test'})
        self.env['sale.order'].create({'partner_id': partner.id})
        doc = self.env['onedrive.document'].new({'name': 'a.pdf'})
        self.assertEqual(doc._get_sale_name(), NO_SALE_FOLDER)

    def test_upload_without_sale_goes_to_generic_folder_and_keeps_both(self):
        graph = _FakeGraph()
        p1, p2, p3, p4 = self._patched(graph)
        with p1, p2, p3, p4:
            doc = self._doc(file_data=base64.b64encode(b'%PDF-1.4 x'))
        self.assertIn(NO_SALE_FOLDER, graph.created_folders)
        self.assertEqual(doc.onedrive_id, 'ITEM-1')
        self.assertTrue(doc.file_url)
        self.assertIn('conflictBehavior=rename', graph.puts[0])

    def test_upload_same_name_in_expedient_keeps_both(self):
        """Repetir un nombre en el mismo expediente no reemplaza ni rompe la transacción."""
        if 'sale.order' not in self.env:
            self.skipTest('sale no instalado')
        partner = self.env['res.partner'].create({'name': 'Cliente test'})
        sale = self.env['sale.order'].create({'partner_id': partner.id})
        graph, items = _FakeGraph(), {}

        def put(url, data=None, **kw):
            # Como Graph: sin "rename", la misma ruta reemplaza y conserva el ID.
            path = url.split('?')[0]
            if 'conflictBehavior=rename' in url:
                path += '#%d' % len(items)
            item_id = items.setdefault(path, 'ITEM-%d' % (len(items) + 1))
            return _Resp(201, {'id': item_id, 'name': 'prueba.pdf', 'size': len(data)})

        graph.put = put
        p1, p2, p3, p4 = self._patched(graph)
        context_sale = patch.object(type(self.env['onedrive.document']), '_get_context_sale_order',
                                    lambda doc: sale)
        with p1, p2, p3, p4, context_sale:
            first = self._doc(file_data=base64.b64encode(b'uno'))
            second = self._doc(file_data=base64.b64encode(b'dos'))
            self.env.flush_all()
        self.assertEqual(first.onedrive_id, 'ITEM-1')
        self.assertEqual(second.onedrive_id, 'ITEM-2')

    def test_retry_dry_run_and_real(self):
        graph = _FakeGraph()
        raw = base64.b64encode(b'contenido')
        # Fallido: binario guardado, sin onedrive_id (simula el fallo en producción).
        p1, p2, p3, p4 = self._patched(graph)
        failing = _FakeGraph()
        failing.put = lambda *a, **k: _Resp(500, {'error': 'boom'})
        f1, f2, f3, f4 = self._patched(failing)
        with f1, f2, f3, f4:
            bad = self._doc(name='malo.pdf', file_data=raw)
        self.assertFalse(bad.onedrive_id)
        # Ya subido: no debe tocarse.
        good = self._doc(name='bueno.pdf', file_data=raw, onedrive_id='KEEP', file_url='https://x')
        self.assertEqual(good.onedrive_id, 'KEEP')

        Doc = self.env['onedrive.document']
        dry = Doc.action_retry_failed_uploads()
        self.assertTrue(dry['dry_run'])
        self.assertIn(bad.id, dry['ids'])
        self.assertNotIn(good.id, dry['ids'])
        self.assertFalse(bad.onedrive_id, 'el dry-run no debe subir nada')
        self.assertEqual(graph.puts, [])

        with p1, p2, p3, p4:
            res = Doc.action_retry_failed_uploads(dry_run=False, commit=False)
        self.assertIn(bad.id, res['uploaded'])
        self.assertTrue(bad.onedrive_id)
        self.assertEqual(good.onedrive_id, 'KEEP')
        self.assertEqual(len(graph.puts), 1)
