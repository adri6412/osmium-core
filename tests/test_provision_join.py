"""First-boot Wi-Fi join: one at a time, and visible while it runs.

The endpoint answers at once and joins in the background. The stage only
reached the status file once a scan in progress let go of the lock, so the
wizard's Connect button looked dead, and every further press queued another
join that deleted the profile the first had just connected with.

Run with:  python tests/test_provision_join.py
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import webui_server as w


class ProvisionJoin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        marker = os.path.join(self.tmp.name, 'marker')
        open(marker, 'w').close()
        for k, v in (('MARKER', marker), ('STATE_DIR', self.tmp.name),
                     ('PROVISION_STATE', os.path.join(self.tmp.name, 'state.json')),
                     ('_wired_connected', lambda: False), ('_get_user', lambda: None)):
            p = mock.patch.object(w, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.c = w.app.test_client()

    def status(self):
        return self.c.get('/api/provision/status').get_json()

    def press(self):
        return self.c.post('/api/provision/wifi_connect', json={'ssid': 'Home', 'password': 'x' * 8})

    def wait_idle(self):
        for _ in range(200):
            if not w._prov_join.locked():
                return
            time.sleep(0.01)
        self.fail('join never finished')

    def test_second_press_does_not_start_another_join(self):
        go, calls = threading.Event(), []

        def join(*a, **k):
            calls.append(a)
            go.wait(5)
            return True, '', None
        with mock.patch.object(w, '_connect_wifi', join):
            self.assertEqual(self.press().status_code, 200)
            self.assertTrue(self.press().get_json()['already_connecting'])
            self.assertEqual(self.status()['stage'], 'connecting')
            go.set()
            self.wait_idle()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.status()['stage'], 'network-ok')

    def test_connecting_is_reported_while_a_scan_holds_the_lock(self):
        with mock.patch.object(w, '_connect_wifi', lambda *a, **k: (False, 'bad key', None)):
            with w._prov_lock:
                self.press()
                self.assertEqual(self.status()['stage'], 'connecting')
            self.wait_idle()
        st = self.status()
        self.assertEqual((st['stage'], st['error']), ('failed', 'bad key'))

    def test_a_crashed_join_can_be_retried(self):
        with mock.patch.object(w, '_connect_wifi', side_effect=RuntimeError('boom')), \
                mock.patch.object(threading, 'excepthook', lambda *_: None):
            self.press()
            self.wait_idle()
        self.assertEqual(self.status()['stage'], 'waiting-wifi')

    def test_join_interrupted_by_a_restart_goes_back_to_the_list(self):
        w._save_prov_state({'stage': 'connecting'})
        self.assertEqual(self.status()['stage'], 'waiting-wifi')
        nets = [{'ssid': 'Home'}]
        with mock.patch.object(w, '_wifi_device', lambda: 'wlan0'), \
                mock.patch.object(w, '_scan_wifi', lambda: nets), \
                mock.patch.object(w, '_boot_mode', lambda: 'live'):
            w._evaluate_provisioning()
        self.assertEqual(self.status()['networks'], nets)


if __name__ == '__main__':
    unittest.main()
