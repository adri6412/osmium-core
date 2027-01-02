"""Tests for the interface resolution in api_server.py (Settings -> Display).

Run with:  python tests/test_ui_resolution.py
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import api_server as a  # noqa: E402


class ResolutionTestCase(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.file = os.path.join(d.name, 'ui-resolution')
        for p in (mock.patch.object(a, 'UI_RESOLUTION_FILE', self.file),
                  mock.patch.object(a, 'UI_RESOLUTION_PENDING_FILE', self.file + '-pending'),
                  mock.patch.object(a, 'UI_RESOLUTION_SCRIPT', __file__),
                  mock.patch.object(a, '_qt_ui_active', lambda: True),
                  mock.patch.object(a, '_update_in_progress', lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(a._ui_resolution_arm, None)

    def script(self, returncode=0):
        """Stands in for hifi-ui-resolution.sh: writes the choice down."""
        def run(cmd, **_kw):
            if not returncode:
                with open(self.file, 'w') as f:
                    f.write(cmd[2] + '\n')
            return mock.Mock(returncode=returncode, stderr='')
        p = mock.patch.object(a.subprocess, 'run', side_effect=run)
        p.start()
        self.addCleanup(p.stop)

    def post(self, **body):
        return a.app.test_client().post('/ui_resolution', json=body).get_json()

    def state(self):
        d = a.ui_resolution_state()
        return d['mode'], d['pending']

    def test_forced_1024x600_is_read_back(self):
        with open(self.file, 'w') as f:
            f.write('1024x600\n')
        self.assertEqual(a.get_ui_resolution(), {'mode': '1024x600'})

    def test_forced_1024x600_reaches_the_script(self):
        with mock.patch.object(a.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(a.set_ui_resolution('1024x600')['success'])
        self.assertEqual(run.call_args[0][0][1:], ['set', '1024x600', '--live'])

    def test_other_sizes_are_refused(self):
        with mock.patch.object(a.subprocess, 'run') as run:
            self.assertFalse(a.set_ui_resolution('800x600')['success'])
        run.assert_not_called()

    def test_confirmed_1024x600_stays(self):
        self.script()
        self.assertTrue(a.set_ui_resolution('1024x600')['pending'])
        self.assertTrue(a.confirm_ui_resolution()['success'])
        self.assertEqual(self.state(), ('1024x600', False))
        self.assertIsNone(a._ui_res_timer)

    def test_refused_goes_back_to_the_previous_one(self):
        self.script()
        a.set_ui_resolution('720')
        a.set_ui_resolution('1024x600')
        self.assertTrue(a.revert_ui_resolution()['success'])
        self.assertEqual(self.state(), ('720', False))

    def test_no_answer_goes_back(self):
        self.script()
        with mock.patch.object(a, 'UI_RESOLUTION_START_SECONDS', 0.05):
            a.set_ui_resolution('1024x600')
            a._ui_res_timer.join(5)
        self.assertEqual(self.state(), ('auto', False))

    def test_countdown_starts_once_when_the_question_is_shown(self):
        self.script()
        a.set_ui_resolution('1024x600')
        self.post(shown=True)
        first = a._ui_res_timer
        self.assertEqual(first.interval, 13)
        self.post(shown=True)
        self.assertIs(a._ui_res_timer, first)

    def test_left_over_after_a_power_cut_goes_back(self):
        self.script()
        a.set_ui_resolution('1024x600')
        a._ui_resolution_arm(None)          # the process is gone, the files stay
        a.revert_ui_resolution()            # what api_server does at start
        self.assertEqual(self.state(), ('auto', False))

    def test_going_back_is_retried_during_an_update(self):
        self.script()
        a.set_ui_resolution('1024x600')
        with mock.patch.object(a, '_update_in_progress', lambda: True):
            self.assertFalse(a.revert_ui_resolution()['success'])
        self.assertEqual(self.state(), ('1024x600', True))
        self.assertEqual(a._ui_res_timer.interval, a.UI_RESOLUTION_RETRY_SECONDS)

    def test_listed_sizes_headless_and_failures_ask_nothing(self):
        self.script()
        self.assertFalse(a.set_ui_resolution('1080')['pending'])
        with mock.patch.object(a, '_qt_ui_active', lambda: False):
            self.assertFalse(a.set_ui_resolution('1024x600')['pending'])
        a.set_ui_resolution('auto')
        self.script(returncode=1)
        res = a.set_ui_resolution('1024x600')
        self.assertEqual((res['success'], res['pending']), (False, False))

    def test_another_choice_replaces_the_question(self):
        self.script()
        a.set_ui_resolution('1024x600')
        a.set_ui_resolution('native')
        self.assertEqual(self.state(), ('native', False))
        self.assertFalse(self.post(confirm=True)['success'])


if __name__ == '__main__':
    unittest.main()
