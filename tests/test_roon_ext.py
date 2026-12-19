"""Roon extension link: pairing, the browse cursor, "play here", and who gets
the DAC when Lyrion and Roon both want to play.

The fake below stands in for python3-roonapi's RoonApi and models Roon's
browse service the way its documentation describes it: one cursor per
extension, item keys valid only for the list they were served in, levels
popped with pop_levels / pop_all, an action row answering something other
than "list".

Run with:  python3 -m unittest tests.test_roon_ext
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import hifi_roon_ext  # noqa: E402

OUT = 'out-osmium'
OTHER = 'out-kitchen'

# title -> children; a string child is an action, a None child a search box
TREE = {
    'Library': {
        'Search': None,
        'Albums': {
            'Kind of Blue': {
                'Play Album': {'Play Now': 'play:album:kob', 'Queue': 'queue:album:kob'},
                'So What': {'Play Now': 'play:track:sowhat', 'Queue': 'queue:track:sowhat'},
            },
        },
    },
    'Qobuz': {'New Releases': {}},
    'Broken': {'Play Now': 'fail'},
}


class FakeApi:
    def __init__(self, token=None):
        self.ready = bool(token)
        self.token = token
        self.core_id = 'core-1'
        self.core_name = 'Roon VM'
        self.outputs = {OUT: {'display_name': 'Osmium', 'zone_id': 'z1'},
                        OTHER: {'display_name': 'Kitchen', 'zone_id': 'z2'}}
        self.zone = {'zone_id': 'z1', 'state': 'stopped', 'outputs': [
            {'output_id': OUT, 'volume': {'type': 'number', 'min': 0, 'max': 80, 'value': 20, 'is_muted': False}}]}
        self._zones = {'z1': self.zone}
        self.tree = TREE
        self.stack, self.gens, self.gen = [TREE], [0], 0
        self.calls = []
        self.played = []
        self.callbacks = []
        self.stopped = False
        self.busy = lambda: False           # is the DAC held by someone else?

    # -- pairing --
    def authorise(self):
        self.token, self.ready = 'tok-1', True

    def register_state_callback(self, cb):
        self.callbacks.append(cb)

    def stop(self):
        self.stopped = True

    # -- zones --
    def zone_by_output_id(self, output_id):
        return self.zone if output_id == OUT and self._zones else None

    def _get_zones(self):
        return {'z1': self.zone}

    def get_image(self, key, scale, w, h):
        return 'http://roon:9330/api/image/%s?w=%s' % (key, w)

    def set_state(self, state, fire=True):
        self.zone['state'] = state
        if fire:
            for cb in self.callbacks:
                cb('zones_changed', ['z1'])

    def playback_control(self, output_id, control):
        self.calls.append(control)
        if control == 'play':
            # a start on a busy device does not stick
            self.zone['state'] = 'stopped' if self.busy() else 'playing'
        elif control == 'pause':
            self.zone['state'] = 'paused'
        elif control == 'stop':
            self.zone['state'] = 'stopped'

    def seek(self, output_id, seconds, method):
        self.calls.append(('seek', seconds))

    def change_volume_raw(self, output_id, value, method):
        if self.outputs_lost_volume:        # roonapi: "This endpoint has fixed volume."
            return None
        self.calls.append(('volume', value))
        return 'MOO/1 COMPLETE Success'

    outputs_lost_volume = False

    def _request(self, command, data=None):
        self.calls.append((command, data))
        return 'MOO/1 COMPLETE Success'

    def mute(self, output_id, mute=True):
        self.calls.append(('mute', mute))

    def shuffle(self, output_id, on):
        self.calls.append(('shuffle', on))

    def repeat(self, output_id, mode):
        self.calls.append(('repeat', mode))

    # -- browse: like the real server, a list gets new row keys every time it
    # is handed out (opened, pop_all, refresh_list) and keeps them when the
    # cursor pops back to it; errors come as a bare string --
    def _push(self, node):
        self.gen += 1
        self.stack.append(node)
        self.gens.append(self.gen)

    def _keys(self):
        return {'%d:%d' % (self.gens[-1], i): title for i, title in enumerate(self.stack[-1])}

    def _header(self):
        node = self.stack[-1]
        lst = {'title': 'L%d' % (len(self.stack) - 1), 'level': len(self.stack) - 1, 'count': len(node)}
        if node and all(isinstance(v, str) for v in node.values()):
            lst['hint'] = 'action_list'
        if 'So What' in node:
            lst.update(title='Kind of Blue', subtitle='Miles Davis', image_key='img1')
        return {'action': 'list', 'list': lst}

    def browse_browse(self, opts):
        assert opts['hierarchy'] == 'browse' and opts['zone_or_output_id'] == OUT
        if opts.get('pop_all'):
            self.stack, self.gens = [], []
            self._push(self.tree)
        elif opts.get('refresh_list'):
            self.gen += 1
            self.gens[-1] = self.gen
        elif 'pop_levels' in opts:
            n = len(self.stack) - opts['pop_levels']
            del self.stack[max(1, n):], self.gens[max(1, n):]
        elif opts.get('item_key'):
            title = self._keys().get(opts['item_key'])
            if title is None:
                return 'MOO/1 COMPLETE InvalidItemKey'
            child = self.stack[-1][title]
            if isinstance(child, str):
                if child == 'fail':
                    return {'action': 'message', 'message': 'Unavailable', 'is_error': True}
                self.played.append(child)
                self.zone['now_playing'] = {'three_line': {'line1': child}}
                self.playback_control(OUT, 'play')
                self.stack.pop(), self.gens.pop()       # out of the action list, by itself
            else:
                self._push(child)
        return self._header()

    def browse_load(self, opts):
        items = []
        for key, title in self._keys().items():
            child = self.stack[-1][title]
            item = {'title': title, 'item_key': key}
            if child is None:
                item['input_prompt'] = {'prompt': 'Search'}
            elif isinstance(child, str):
                item['hint'] = 'action'
            elif child and all(isinstance(v, str) for v in child.values()):
                item['hint'] = 'action_list'
            else:
                item['hint'] = 'list'
            if title == 'Kind of Blue':
                item.update(subtitle='Miles Davis', image_key='img1')
            items.append(item)
        return {'items': items[opts['offset']:opts['offset'] + opts['count']]}


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = os.path.join(self.tmp.name, 'roon.json')
        self.api = None
        self.server = ('10.0.0.5', 9330)
        self.lms = 'stop'               # the box's Lyrion player
        self.holder = ''                # process holding the DAC
        self.release_after = 2          # polls squeezelite keeps the DAC after a pause
        self.connects = []

    def link(self, paired=True, zone=OUT):
        if paired:
            with open(self.conf, 'w') as f:
                json.dump({'token': 'tok-1', 'core_id': 'core-1', 'output_id': zone}, f)

        def connect(appinfo, token, host, port):
            self.connects.append((appinfo, token, host, port))
            self.api = FakeApi(token)
            self.api.busy = lambda: self.holder == 'squeezelite'
            return self.api

        def lms_pause():
            self.lms = 'pause'

        def dac_holder():
            if self.holder == 'squeezelite' and self.lms != 'play':
                self.release_after -= 1
                if self.release_after <= 0:
                    self.holder = ''
            return self.holder

        self.slept = []
        link = hifi_roon_ext.RoonLink(
            name='Salotto', uid='abcd1234', lms_playing=lambda: self.lms == 'play', lms_pause=lms_pause,
            dac_holder=dac_holder, connect=connect, discover=lambda core_id: self.server,
            config_path=self.conf, sleep=self.slept.append)
        link.tick(now=100.0)            # discovery + connect
        link.tick(now=101.0)
        return link


class PairingTests(LinkCase):
    def test_no_server_keeps_searching_politely(self):
        self.server = (None, None)
        link = self.link(paired=False)
        self.assertEqual(self.connects, [])
        st = link.status()
        self.assertFalse(st['found'] or st['connected'] or st['waiting'])
        self.server = ('10.0.0.5', 9330)
        link.tick(now=102.0)            # too soon after the last search
        self.assertEqual(self.connects, [])
        link.tick(now=120.0)
        self.assertEqual(len(self.connects), 1)

    def test_first_run_waits_for_the_owner_then_keeps_the_token(self):
        link = self.link(paired=False)
        appinfo, token, host, port = self.connects[0]
        self.assertIsNone(token)
        self.assertEqual(appinfo['display_name'], 'Osmium (Salotto)')
        self.assertTrue(appinfo['extension_id'].endswith('.abcd1234'))
        self.assertTrue(link.status()['waiting'])
        link.tick(now=500.0)            # unpaired: never gives up on the socket
        self.assertFalse(self.api.stopped)
        self.api.authorise()
        link.tick(now=501.0)
        with open(self.conf) as f:
            saved = json.load(f)
        self.assertEqual((saved['token'], saved['core_id']), ('tok-1', 'core-1'))
        self.assertEqual(os.stat(self.conf).st_mode & 0o777, 0o600)
        st = link.status()
        self.assertTrue(st['connected'])
        self.assertFalse(st['waiting'])
        self.assertEqual(st['core'], 'Roon VM')
        self.assertEqual([z['name'] for z in st['zones']], ['Kitchen', 'Osmium'])

    def test_paired_link_reuses_the_token(self):
        self.link()
        self.assertEqual(self.connects[0][1], 'tok-1')

    def test_paired_server_gone_is_searched_again(self):
        link = self.link()
        first = self.api
        first.ready = False
        link.tick(now=200.0)
        link.tick(now=250.0)
        self.assertFalse(first.stopped)
        link.tick(now=200.0 + 121)
        self.assertTrue(first.stopped)
        link.tick(now=400.0)
        self.assertEqual(len(self.connects), 2)

    def test_zone_table_lost_at_start_is_read_again(self):
        link = self.link()
        self.api._zones = {}                            # the library's start-up race
        self.assertFalse(link.control('play'))
        link.tick(now=200.0)
        self.assertTrue(link.control('play'))

    def test_zone_choice(self):
        link = self.link(zone='')
        self.assertEqual(link.browse()['code'], 'noZone')
        self.assertFalse(link.set_zone('nope'))
        self.assertTrue(link.set_zone(OUT))
        self.assertEqual(link.status()['zone_name'], 'Osmium')
        with open(self.conf) as f:
            self.assertEqual(json.load(f)['output_id'], OUT)
        self.assertTrue(link.browse()['ok'])


class BrowseTests(LinkCase):
    def test_root_and_descent(self):
        link = self.link()
        root = link.browse()
        self.assertEqual([i['title'] for i in root['items']], ['Library', 'Qobuz', 'Broken'])
        self.assertEqual(root['level'], 0)
        lib = link.browse(key=root['items'][0]['key'], level=0)
        self.assertEqual([i['title'] for i in lib['items']], ['Albums'])     # the search box is hidden
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        row = albums['items'][0]
        self.assertEqual((row['title'], row['subtitle'], row['kind']), ('Kind of Blue', 'Miles Davis', 'list'))
        self.assertIn('img1', row['image'])
        self.assertEqual(albums['level'], 2)

    def test_back_then_into_another_branch(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        link.browse(key=lib['items'][0]['key'], level=1)
        # the kiosk went back to the root on its own and taps Qobuz: the cursor is two levels down
        qobuz = link.browse(key=root['items'][1]['key'], level=0)
        self.assertEqual([i['title'] for i in qobuz['items']], ['New Releases'])
        again = link.browse(level=1)                    # re-show a level
        self.assertEqual(again['level'], 1)

    def test_keys_of_a_list_on_screen_stay_good(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        # a further page of the same list does not hand out new keys
        more = link.browse(key=lib['items'][0]['key'], level=1, offset=1)
        self.assertEqual((more['ok'], more['level'], more['items']), (True, 2, []))
        self.assertTrue(link.browse(key=albums['items'][0]['key'], level=2)['ok'])
        # back on the root the kiosk still holds: its old rows open
        self.assertEqual(link.browse(key=root['items'][1]['key'], level=0)['level'], 1)

    def roon_restarts(self):
        self.api.browse_browse({'hierarchy': 'browse', 'zone_or_output_id': OUT, 'pop_all': True})

    def test_lost_session_is_walked_again_by_names(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        self.roon_restarts()
        # the kiosk still shows the albums and taps one: none of its keys is good any more
        album = link.browse(key=albums['items'][0]['key'], level=2)
        self.assertEqual((album['ok'], album['title'], album['level']), (True, 'Kind of Blue', 3))
        self.assertEqual([i['title'] for i in album['items']], ['Play Album', 'So What'])
        self.roon_restarts()
        again = link.browse(key=lib['items'][0]['key'], level=1)       # and a row two lists up
        self.assertEqual([i['title'] for i in again['items']], ['Kind of Blue'])

    def test_a_row_that_is_gone_says_stale(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        self.assertEqual(link.browse(key='9:9', level=0), {'ok': False, 'code': 'stale'})   # never handed out
        self.api.tree = {'Qobuz': {'New Releases': {}}}                 # the library left Roon
        self.roon_restarts()
        self.assertEqual(link.browse(key=lib['items'][0]['key'], level=1), {'ok': False, 'code': 'stale'})
        self.assertEqual(link.play(lib['items'][0]['key'], level=1), {'ok': False, 'code': 'stale'})

    def test_a_key_of_another_list_is_not_opened_blindly(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        # the cursor moves to another list of the same level, behind the kiosk's back
        qobuz = link.browse(key=root['items'][1]['key'], level=0)
        link.browse(key=qobuz['items'][0]['key'], level=1)
        self.assertEqual(link.play(albums['items'][0]['key'], level=2), {'ok': True})
        self.assertEqual(self.api.played, ['play:album:kob'])

    def test_list_by_id_and_by_path(self):
        link = self.link()
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        self.assertEqual(albums['path'], [['Library', ''], ['Albums', '']])
        self.assertFalse(albums['album'])
        more = link.browse(list_id=albums['list'], offset=1)             # a further page: same list, same keys
        self.assertEqual((more['list'], more['items']), (albums['list'], []))
        self.roon_restarts()
        shown = link.browse(list_id=albums['list'])                      # shown again after Roon forgot it
        self.assertEqual([i['title'] for i in shown['items']], ['Kind of Blue'])
        self.assertEqual(link.browse(list_id=9999)['code'], 'stale')
        # a list from its names alone: what a disc kept in the changer has
        other = self.link()
        album = other.browse(path=albums['path'] + [['Kind of Blue', 'Miles Davis']])
        self.assertEqual((album['title'], album['subtitle'], album['album']), ('Kind of Blue', 'Miles Davis', True))
        self.assertIn('img1', album['image'])
        self.assertEqual(other.browse(path=[['Library', ''], ['Nope', '']])['code'], 'stale')

    def test_offline(self):
        link = self.link()
        self.api.ready = False
        self.assertEqual(link.browse()['code'], 'offline')
        self.assertEqual(link.play('0:0')['code'], 'offline')
        self.assertFalse(link.control('play'))
        self.assertFalse(link.now()['active'])


class PlayTests(LinkCase):
    def album(self, link):
        root = link.browse()
        lib = link.browse(key=root['items'][0]['key'], level=0)
        albums = link.browse(key=lib['items'][0]['key'], level=1)
        return link.browse(key=albums['items'][0]['key'], level=2)

    def test_track_plays_now_and_the_view_stays_valid(self):
        link = self.link()
        album = self.album(link)
        track = album['items'][1]
        self.assertEqual((track['title'], track['kind']), ('So What', 'play'))
        self.assertEqual(link.play(track['key'], level=3), {'ok': True})
        self.assertEqual(self.api.played, ['play:track:sowhat'])
        self.assertEqual(len(self.api.stack) - 1, 3)    # cursor back on the album
        self.assertEqual(link.play(album['items'][0]['key'], level=3), {'ok': True})
        self.assertEqual(self.api.played[-1], 'play:album:kob')

    def test_queue_and_play_by_names(self):
        link = self.link()
        album = self.album(link)
        self.assertEqual(link.play(album['items'][1]['key'], level=3, action='queue'), {'ok': True})
        self.assertEqual(self.api.played, ['queue:track:sowhat'])
        self.assertEqual(link.play(album['items'][1]['key'], level=3, action='next')['code'], 'notPlayable')
        path = album['path']
        self.assertEqual(path[-1], ['Kind of Blue', 'Miles Davis'])
        other = self.link()
        self.assertEqual(other.play(path=path, action='queue'), {'ok': True})
        self.assertEqual(self.api.played[-1], 'queue:album:kob')
        self.assertEqual(other.play(path=path), {'ok': True})
        self.assertEqual(self.api.played[-1], 'play:album:kob')
        self.assertEqual(other.play(path=[])['code'], 'stale')

    def test_queueing_leaves_lyrion_alone(self):
        link = self.link()
        album = self.album(link)
        self.lms, self.holder = 'play', 'squeezelite'
        self.assertEqual(link.play(album['items'][1]['key'], level=3, action='queue'), {'ok': True})
        self.assertEqual(self.lms, 'play')

    def test_action_that_roon_refuses(self):
        link = self.link()
        root = link.browse()
        self.assertEqual(link.play(root['items'][2]['key'], level=0), {'ok': False, 'code': 'notPlayable'})
        self.assertEqual(link.play(root['items'][1]['key'], level=0)['code'], 'notPlayable')   # nothing playable inside

    def test_play_here_takes_the_dac_from_lyrion_first(self):
        link = self.link()
        album = self.album(link)
        self.lms, self.holder = 'play', 'squeezelite'
        self.assertEqual(link.play(album['items'][1]['key'], level=3), {'ok': True})
        self.assertEqual(self.lms, 'pause')
        self.assertTrue(self.slept)                     # it waited for squeezelite to let go
        self.assertEqual(self.api.zone['state'], 'playing')
        self.assertTrue(link.now()['active'])


class ArbiterTests(LinkCase):
    def test_roon_remote_start_while_lyrion_plays(self):
        link = self.link()
        self.lms, self.holder = 'play', 'squeezelite'
        # Roon tries, finds the device busy and gives up before the next tick
        self.api.set_state('playing')
        self.api.set_state('stopped')
        link.tick(now=102.0)
        self.assertEqual(self.lms, 'pause')
        self.assertEqual(self.api.calls, ['play'])      # told again once the device was free
        self.assertEqual(self.api.zone['state'], 'playing')

    def test_roon_start_with_lyrion_idle_touches_nothing(self):
        link = self.link()
        self.api.set_state('playing')
        link.tick(now=102.0)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.lms, 'stop')
        self.assertTrue(link.now()['active'] is False)  # nothing on the zone to show yet

    def test_lyrion_start_stops_roon(self):
        link = self.link()
        self.api.zone['now_playing'] = {'three_line': {'line1': 'So What'}}
        self.api.set_state('playing')
        link.tick(now=102.0)
        self.assertTrue(link.now()['active'])
        self.lms = 'play'
        link.tick(now=103.0)
        self.assertEqual(self.api.calls, ['stop'])
        self.assertFalse(link.now()['active'])
        # stragglers from Roon still saying "playing" must not bounce Lyrion
        self.api.zone['state'] = 'playing'
        for cb in self.api.callbacks:
            cb('zones_changed', ['z1'])
        self.api.zone['state'] = 'paused'
        link.tick(now=104.0)
        self.assertEqual(self.lms, 'play')

    def test_paused_roon_stays_on_screen_until_lyrion_plays(self):
        link = self.link()
        self.api.zone['now_playing'] = {'three_line': {'line1': 'So What'}}
        self.api.set_state('playing')
        link.tick(now=102.0)
        self.api.set_state('paused')
        link.tick(now=103.0)
        now = link.now()
        self.assertEqual((now['active'], now['state']), (True, 'pause'))
        self.lms = 'play'
        link.tick(now=104.0)
        self.assertFalse(link.now()['active'])
        self.assertEqual(self.api.calls, [])            # already paused: nothing to send


class NowAndControlTests(LinkCase):
    def test_now_playing_shape(self):
        link = self.link()
        self.api.zone.update(
            state='playing', display_name='Salotto', seek_position=42, is_seek_allowed=True, is_next_allowed=True,
            settings={'shuffle': True, 'loop': 'loop_one'},
            now_playing={'three_line': {'line1': 'So What', 'line2': 'Miles Davis', 'line3': 'Kind of Blue'},
                         'length': 545, 'seek_position': 40, 'image_key': 'img1'})
        link.tick(now=102.0)
        now = link.now()
        self.assertEqual((now['title'], now['artist'], now['album']), ('So What', 'Miles Davis', 'Kind of Blue'))
        self.assertEqual((now['state'], now['elapsed'], now['duration']), ('play', 42, 545))
        self.assertEqual(now['volume'], 25)             # 20 on a 0..80 scale
        self.assertTrue(now['can_seek'] and now['can_next'] and not now['can_prev'])
        self.assertEqual((now['shuffle'], now['repeat']), (True, 'one'))
        self.assertIn('img1', now['image'])
        self.assertTrue(now['linked'])
        self.assertEqual(now['zone'], 'Salotto')        # the kiosk's player picker names it

    def test_fixed_volume_output_has_no_volume(self):
        link = self.link()
        self.api.zone['outputs'][0].pop('volume')
        self.assertIsNone(link.now()['volume'])
        self.assertFalse(link.control('volume', 50))

    def test_controls(self):
        link = self.link()
        self.api.zone['state'] = 'paused'
        self.assertTrue(link.control('playpause'))
        self.assertTrue(link.control('playpause'))
        self.assertTrue(link.control('next'))
        self.assertTrue(link.control('seek', 61.7))
        self.assertTrue(link.control('volume', 50))
        self.assertTrue(link.control('shuffle', True))
        self.assertTrue(link.control('repeat', 'all'))
        self.assertTrue(link.control('mute', True))
        self.assertFalse(link.control('explode'))
        self.assertEqual(self.api.calls, ['play', 'pause', 'next', ('seek', 61), ('volume', 40),
                                          ('shuffle', True), ('repeat', 'loop'), ('mute', True)])

    def test_volume_goes_through_when_roonapi_lost_the_output_volume(self):
        # seen on the Dell: mute worked, the volume was answered "ok" and
        # stayed where it was
        link = self.link()
        self.api.outputs_lost_volume = True
        self.assertTrue(link.control('volume', 50))
        self.assertEqual(self.api.calls, [('com.roonlabs.transport:2/change_volume',
                                           {'output_id': OUT, 'how': 'absolute', 'value': 40})])

    def test_resume_from_the_kiosk_takes_the_dac(self):
        link = self.link()
        self.api.zone['state'] = 'paused'
        self.lms, self.holder = 'play', 'squeezelite'
        self.assertTrue(link.control('play'))
        self.assertEqual(self.lms, 'pause')
        self.assertEqual(self.api.zone['state'], 'playing')


class PcmHolderTests(unittest.TestCase):
    def test_reads_the_owner_of_an_open_stream(self):
        with tempfile.TemporaryDirectory() as root:
            sub = os.path.join(root, 'D50s', 'pcm0p', 'sub0')
            os.makedirs(sub)
            os.makedirs(os.path.join(root, 'D50s', 'pcm0c', 'sub0'))
            with open(os.path.join(sub, 'status'), 'w') as f:
                f.write('closed\n')
            self.assertEqual(hifi_roon_ext.pcm_holder('D50s', root), '')
            with open(os.path.join(sub, 'status'), 'w') as f:
                f.write('state: RUNNING\nowner_pid   : %d\ntrigger_time: 1.0\n' % os.getpid())
            with open('/proc/%d/comm' % os.getpid()) as f:
                me = f.read().strip()
            self.assertEqual(hifi_roon_ext.pcm_holder('D50s', root), me)
            self.assertEqual(hifi_roon_ext.pcm_holder('missing', root), '')


if __name__ == '__main__':
    unittest.main()
