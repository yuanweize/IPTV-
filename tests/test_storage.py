import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import iptv_manager as iptv

GOOD = b'#EXTM3U\n#EXTINF:-1,Example\nhttps://example.invalid/video\n'
OLD = '#EXTM3U\n#EXTINF:-1,Previous\nhttps://example.invalid/old\n'

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = GOOD if self.path == '/valid' else b'x' * (2 * 1024 * 1024) if self.path == '/oversized' else b'#EXTINF:-1,Missing header\nhttps://example.invalid/video\n'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
    def log_message(self, *_):
        pass

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.config = self.base / 'settings.json'
        self.target = self.base / 'data/domestic.m3u'
        self.target.parent.mkdir()
        self.target.write_text(OLD)
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()
    def write_config(self, source='valid', filename='domestic.m3u'):
        self.config.write_text(json.dumps({
            'sources': {'domestic': {'url': 'http://127.0.0.1:{}/{}'.format(self.server.server_port, source), 'filename': filename},
                        'international': {'enabled': False}},
            'directories': {'base_dir': str(self.base)},
            'download': {'retry_count': 1, 'max_size_mb': 1},
            'maintenance': {'enable_cleanup': False}
        }))
    def run_cli(self):
        return subprocess.run([sys.executable, str(Path(iptv.__file__).resolve()), '--config', str(self.config), '--download'],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    def test_valid_download_replaces_and_backs_up(self):
        self.write_config()
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), GOOD)
        self.assertEqual([p.read_text() for p in (self.base / 'backup').glob('*')], [OLD])
    def test_invalid_download_preserves_existing(self):
        self.write_config('invalid')
        self.assertEqual(self.run_cli().returncode, 1)
        self.assertEqual(self.target.read_text(), OLD)
    def test_oversize_preserves_existing(self):
        self.write_config('oversized')
        self.assertEqual(self.run_cli().returncode, 1)
        self.assertEqual(self.target.read_text(), OLD)
    def test_filename_traversal_rejected(self):
        self.write_config(filename='../outside.m3u')
        self.assertEqual(self.run_cli().returncode, 1)
        self.assertFalse((self.base / 'outside.m3u').exists())
    def test_failed_replace_leaves_no_temporary_files(self):
        with patch.object(iptv.os, 'replace', side_effect=OSError('fixture')):
            with self.assertRaises(OSError):
                iptv.IPTVDownloader._atomic_write(self.target, 'new')
        self.assertEqual(self.target.read_text(), OLD)
        self.assertEqual(list(self.target.parent.glob('.iptv-*')), [])
    def test_symbolic_link_not_followed(self):
        external = self.base / 'external.txt'
        external.write_text('keep')
        self.target.unlink()
        self.target.symlink_to(external)
        self.write_config()
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertEqual(external.read_text(), 'keep')
        self.assertEqual(self.target.read_bytes(), GOOD)
        self.assertFalse(self.target.is_symlink())
    def test_uninstall_refuses_non_installation(self):
        self.write_config()
        manager = type('Manager', (), {'config': iptv.IPTVConfig(str(self.config))})()
        with self.assertRaises(ValueError):
            iptv._uninstall_target(manager)
    def test_uninstall_preserves_data(self):
        for name in ('iptv_manager.py', 'languages.py', 'requirements.txt', 'config.json', 'unrelated.txt'):
            (self.base / name).write_text('fixture')
        iptv._remove_program_files(self.base)
        self.assertTrue((self.base / 'config.json').exists())
        self.assertTrue((self.base / 'unrelated.txt').exists())
        self.assertTrue(self.target.exists())
        self.assertFalse((self.base / 'iptv_manager.py').exists())
    def test_cleanup_never_removes_unrelated_files(self):
        self.write_config()
        config = iptv.IPTVConfig(str(self.config))
        config.config['maintenance']['enable_cleanup'] = True
        backup = self.base / 'backup'
        backup.mkdir()
        for name in ('domestic_20000101_010101.m3u', 'personal.txt'):
            p = backup / name
            p.write_text('fixture')
            past = time.time() - 365 * 86400
            os.utime(str(p), (past, past))
        iptv.IPTVMaintenance(config).cleanup_old_backups()
        self.assertFalse((backup / 'domestic_20000101_010101.m3u').exists())
        self.assertTrue((backup / 'personal.txt').exists())

if __name__ == '__main__':
    unittest.main()
