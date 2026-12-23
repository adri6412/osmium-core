"""Roon Bridge switch: the owner's choice, the install onto /data, and the
rule that Roon and the DSP are never on together.

The Bridge is not in the image. The first time the switch goes on the tarball
is downloaded and unpacked, and only then is the unit started; if that fails
the switch must not stay on with nothing behind it. A re-install must leave
the working Bridge in place until the new one is complete.

Run with:  python3 -m unittest tests.test_roon
"""
import io
import os
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import api_server  # noqa: E402
import hifi_roon   # noqa: E402


def make_package(path, members):
    """A .tar.bz2 with the given {name: (text, mode)} members."""
    with tarfile.open(path, 'w:bz2') as tar:
        for name, (text, mode) in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))


GOOD = {
    'RoonBridge/start.sh': ('#!/bin/sh\n', 0o755),
    'RoonBridge/VERSION': ('200701683\n2.71 (build 1683) production\nproduction\n', 0o644),
    'RoonBridge/Bridge/RoonBridge': ('binary', 0o755),
}


class RoonCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        roon = os.path.join(root, 'roon')
        self.calls = []
        self.systemctl_ok = True

        def systemctl(action):
            self.calls.append(action)
            return self.systemctl_ok

        for patcher in (
            mock.patch.object(hifi_roon, 'ROON_DIR', roon),
            mock.patch.object(hifi_roon, 'BRIDGE_DIR', os.path.join(roon, 'RoonBridge')),
            mock.patch.object(hifi_roon, 'DATA_DIR', os.path.join(roon, 'data')),
            mock.patch.object(hifi_roon, 'ENABLED_FILE', os.path.join(root, 'etc', 'roon-enabled')),
            mock.patch.object(hifi_roon, '_systemctl', systemctl),
            mock.patch.object(hifi_roon, '_unit_exists', lambda: True),
            mock.patch.object(hifi_roon, '_running', lambda: False),
            mock.patch.object(hifi_roon, '_job', {'running': False, 'progress': 0, 'error': ''}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def package(self, members=GOOD):
        path = os.path.join(self.tmp.name, 'pkg.tar.bz2')
        make_package(path, members)
        return 'file://' + path

    def wait_install(self):
        for t in threading.enumerate():
            if t.name == 'roon-install':
                t.join(10)


class InstallTests(RoonCase):
    def test_unpacks_the_bridge_and_keeps_exec_bits(self):
        seen = []
        hifi_roon.install_bridge(seen.append, url=self.package())
        self.assertTrue(hifi_roon.installed())
        self.assertTrue(os.access(os.path.join(hifi_roon.BRIDGE_DIR, 'start.sh'), os.X_OK))
        self.assertEqual(hifi_roon.version(), '2.71 (build 1683)')
        self.assertEqual(seen[-1], 100)
        self.assertEqual(seen, sorted(seen))
        self.assertTrue(os.path.isdir(hifi_roon.DATA_DIR))
        left = sorted(os.listdir(hifi_roon.ROON_DIR))
        self.assertEqual(left, ['RoonBridge', 'data'])      # no staging dirs, no tarball

    def test_bad_package_leaves_the_previous_install_alone(self):
        hifi_roon.install_bridge(url=self.package())
        marker = os.path.join(hifi_roon.BRIDGE_DIR, 'marker')
        open(marker, 'w').close()
        with self.assertRaises(IOError):
            hifi_roon.install_bridge(url=self.package({'Other/readme': ('x', 0o644)}))
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(sorted(os.listdir(hifi_roon.ROON_DIR)), ['RoonBridge', 'data'])

    def test_a_member_escaping_the_target_is_refused(self):
        members = dict(GOOD)
        members['../escaped'] = ('x', 0o644)
        with self.assertRaises(Exception):
            hifi_roon.install_bridge(url=self.package(members))
        self.assertFalse(hifi_roon.installed())
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'escaped')))

    def test_unsupported_cpu_has_no_package(self):
        with mock.patch.object(hifi_roon.platform, 'machine', lambda: 'armv7l'):
            self.assertEqual(hifi_roon.package_url(), '')
            self.assertFalse(hifi_roon.available())
            self.assertEqual(hifi_roon.set_enabled(True), (False, 'unavailable'))
        self.assertFalse(hifi_roon.enabled())


class SwitchTests(RoonCase):
    def test_first_activation_installs_then_starts(self):
        with mock.patch.object(hifi_roon, 'package_url', self.package):
            self.assertEqual(hifi_roon.set_enabled(True), (True, ''))
            self.wait_install()
        st = hifi_roon.status()
        self.assertTrue(st['enabled'] and st['installed'])
        self.assertFalse(st['installing'])
        self.assertEqual(st['error'], '')
        self.assertEqual(self.calls, ['restart'])

    def test_failed_download_turns_the_switch_back_off(self):
        missing = 'file://' + os.path.join(self.tmp.name, 'nope.tar.bz2')
        with mock.patch.object(hifi_roon, 'package_url', lambda: missing):
            self.assertEqual(hifi_roon.set_enabled(True), (True, ''))
            self.wait_install()
        st = hifi_roon.status()
        self.assertFalse(st['enabled'])
        self.assertFalse(st['installing'])
        self.assertTrue(st['error'])
        self.assertEqual(self.calls, [])

    def test_switched_off_during_the_download_does_not_start(self):
        real = hifi_roon.install_bridge

        def install_and_change_mind(progress):
            real(progress, url=self.package())
            hifi_roon._write_enabled(False)

        with mock.patch.object(hifi_roon, 'install_bridge', install_and_change_mind), \
                mock.patch.object(hifi_roon, 'package_url', lambda: 'file:///unused'):
            hifi_roon.set_enabled(True)
            self.wait_install()
        self.assertTrue(hifi_roon.installed())
        self.assertEqual(self.calls, [])
        self.assertEqual(hifi_roon.status()['error'], '')

    def test_already_installed_starts_at_once(self):
        hifi_roon.install_bridge(url=self.package())
        with mock.patch.object(hifi_roon, 'package_url', lambda: 'file:///unused'):
            self.assertEqual(hifi_roon.set_enabled(True), (True, ''))
        self.assertTrue(hifi_roon.enabled())
        self.assertEqual(self.calls, ['restart'])
        self.assertFalse(hifi_roon.status()['installing'])

    def test_start_failure_is_reported_and_not_persisted(self):
        hifi_roon.install_bridge(url=self.package())
        self.systemctl_ok = False
        with mock.patch.object(hifi_roon, 'package_url', lambda: 'file:///unused'):
            self.assertEqual(hifi_roon.set_enabled(True), (False, 'startFailed'))
        self.assertFalse(hifi_roon.enabled())

    def test_off_stops_the_unit_and_keeps_the_install(self):
        hifi_roon.install_bridge(url=self.package())
        hifi_roon._write_enabled(True)
        self.assertEqual(hifi_roon.set_enabled(False), (True, ''))
        self.assertFalse(hifi_roon.enabled())
        self.assertTrue(hifi_roon.installed())
        self.assertEqual(self.calls, ['stop'])


class ApiTests(RoonCase):
    def setUp(self):
        super().setUp()
        self.dsp = {'enabled': False, 'crossfeed': False, 'room_correction': False,
                    'bands': [], 'balance': 0, 'preset': ''}
        for patcher in (
            mock.patch.object(api_server, '_read_dsp_state', lambda: dict(self.dsp)),
            mock.patch.object(api_server, '_update_in_progress', lambda: False),
            mock.patch.object(api_server, '_dsp_available', lambda: True),
            # no real Roon discovery from a test run
            mock.patch.object(api_server.hifi_roon_ext, 'library_available', lambda: False),
            mock.patch.object(api_server, '_roon_link', None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = api_server.app.test_client()

    def test_status_shape(self):
        st = self.client.get('/roon/status').get_json()
        for key in ('available', 'enabled', 'installed', 'running', 'version',
                    'installing', 'progress', 'error', 'dsp_on'):
            self.assertIn(key, st)
        self.assertFalse(st['enabled'])

    def test_roon_refused_while_the_dsp_is_on(self):
        self.dsp['enabled'] = True
        r = self.client.post('/roon/enable', json={'enabled': True}).get_json()
        self.assertFalse(r['success'])
        self.assertEqual(r['code'], 'roon.dspOn')
        self.assertTrue(r['message'])
        self.assertFalse(hifi_roon.enabled())

    def test_roon_can_always_be_turned_off(self):
        self.dsp['enabled'] = True
        hifi_roon._write_enabled(True)
        r = self.client.post('/roon/enable', json={'enabled': False}).get_json()
        self.assertTrue(r['success'])
        self.assertFalse(r['enabled'])

    def test_roon_refused_during_an_update(self):
        with mock.patch.object(api_server, '_update_in_progress', lambda: True):
            r = self.client.post('/roon/enable', json={'enabled': True}).get_json()
        self.assertFalse(r['success'])
        self.assertFalse(hifi_roon.enabled())

    def test_enable_reports_the_download(self):
        with mock.patch.object(hifi_roon, 'package_url', self.package):
            gate = threading.Event()
            real = hifi_roon.install_bridge

            def slow(progress):
                gate.wait(10)
                real(progress)

            with mock.patch.object(hifi_roon, 'install_bridge', slow):
                r = self.client.post('/roon/enable', json={'enabled': True}).get_json()
                self.assertTrue(r['success'])
                self.assertTrue(r['installing'])
                gate.set()
                self.wait_install()
        self.assertTrue(self.client.get('/roon/status').get_json()['installed'])

    def test_dsp_refused_while_roon_is_on(self):
        hifi_roon._write_enabled(True)
        r = api_server.set_dsp({'enabled': True})
        self.assertFalse(r['success'])
        self.assertEqual(r['code'], 'dsp.roonOn')
        self.assertTrue(r['message'])


class FakeLink:
    def __init__(self, **kw):
        self.kw, self.started, self.stopped, self.zone = kw, False, False, ''

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def status(self):
        return {'connected': True, 'found': True, 'waiting': False, 'core': 'Roon VM',
                'zones': [{'id': 'o1', 'name': 'Osmium'}], 'zone': self.zone, 'zone_name': ''}

    def set_zone(self, output_id):
        if output_id != 'o1':
            return False
        self.zone = output_id
        return True

    def now(self):
        return {'active': True, 'state': 'play', 'title': 'So What'}

    def browse(self, key='', level=0, offset=0, list_id=0, path=None):
        if key == 'gone':
            return {'ok': False, 'code': 'stale'}
        return {'ok': True, 'title': 'Roon', 'level': level, 'offset': offset, 'total': 1,
                'items': [{'title': 'Library', 'key': '0:0', 'kind': 'list'}]}

    def play(self, key, level=0, action='play', path=None):
        return {'ok': True} if key == '3:1' else {'ok': False, 'code': 'notPlayable'}

    def control(self, action, value=None):
        return action == 'pause'


class LibraryApiTests(ApiTests):
    def setUp(self):
        super().setUp()
        for patcher in (
            mock.patch.object(api_server.hifi_roon_ext, 'library_available', lambda: True),
            mock.patch.object(api_server.hifi_roon_ext, 'RoonLink', FakeLink),
            mock.patch.object(api_server, '_current_player_name', lambda: 'Salotto'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def on(self):
        hifi_roon._write_enabled(True)
        return api_server._roon_link_sync()

    def test_link_follows_the_switch(self):
        self.assertIsNone(api_server._roon_link_sync())
        link = self.on()
        self.assertTrue(link.started)
        self.assertEqual(link.kw['name'], 'Salotto')
        self.assertIs(api_server._roon_link_sync(), link)       # one link, not one per call
        r = self.client.post('/roon/enable', json={'enabled': False}).get_json()
        self.assertTrue(r['success'])
        self.assertIsNone(api_server._roon_link)
        for _ in range(100):
            if link.stopped:
                break
            time.sleep(0.02)
        self.assertTrue(link.stopped)
        self.assertFalse(r['link']['connected'])

    def test_everything_answers_politely_with_roon_off(self):
        self.assertEqual(self.client.get('/roon/now').get_json(), {'active': False, 'linked': False})
        r = self.client.post('/roon/browse', json={}).get_json()
        self.assertEqual((r['ok'], r['code']), (False, 'roon.offline'))
        self.assertTrue(r['message'])
        self.assertFalse(self.client.post('/roon/play', json={'key': '3:1'}).get_json()['ok'])
        self.assertFalse(self.client.post('/roon/control', json={'action': 'pause'}).get_json()['ok'])
        self.assertFalse(self.client.post('/roon/zone', json={'zone': 'o1'}).get_json()['success'])

    def test_status_carries_the_link(self):
        self.on()
        st = self.client.get('/roon/status').get_json()
        self.assertTrue(st['library'])
        self.assertEqual(st['link']['core'], 'Roon VM')

    def test_zone(self):
        self.on()
        r = self.client.post('/roon/zone', json={'zone': 'nope'}).get_json()
        self.assertEqual((r['success'], r['code']), (False, 'roon.zoneFailed'))
        r = self.client.post('/roon/zone', json={'zone': 'o1'}).get_json()
        self.assertTrue(r['success'])
        self.assertEqual(r['link']['zone'], 'o1')

    def test_browse_play_control_now(self):
        self.on()
        r = self.client.post('/roon/browse', json={'key': '', 'level': 0}).get_json()
        self.assertEqual(r['items'][0]['title'], 'Library')
        r = self.client.post('/roon/browse', json={'key': 'gone', 'level': 'x'}).get_json()
        self.assertEqual(r['code'], 'roon.stale')
        self.assertTrue(self.client.post('/roon/play', json={'key': '3:1', 'level': 3}).get_json()['ok'])
        r = self.client.post('/roon/play', json={'key': 'bad'}).get_json()
        self.assertEqual(r['code'], 'roon.notPlayable')
        self.assertTrue(self.client.post('/roon/control', json={'action': 'pause'}).get_json()['ok'])
        self.assertFalse(self.client.post('/roon/control', json={'action': 'x'}).get_json()['ok'])
        self.assertEqual(self.client.get('/roon/now').get_json()['title'], 'So What')


if __name__ == '__main__':
    unittest.main()
