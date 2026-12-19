"""Roon extension — lets the kiosk browse the Roon library and play it here.

Roon never hands out files or streams: music from Roon reaches this box only
because the box is a Roon zone (Roon Bridge, see hifi_roon.py). What this
module adds is the remote-control side, through Roon's extension API: find the
Roon Server on the network, register as the extension "Osmium" (the owner
enables it once in Roon → Settings → Extensions), browse, tell Roon "play this
on the Osmium zone", and report what that zone is playing.

It runs inside api_server (one long-lived RoonLink), not as a service of its
own. The Roon client library (python3-roonapi) is imported lazily: without it
everything here answers "not available" and the Bridge switch still works.

Sharing the DAC. squeezelite and Roon Bridge both open the ALSA device
directly, so only one can play. The link arbitrates "last one to start wins":
  - Roon starts (from the kiosk or from any Roon remote) → the box's Lyrion
    player is paused, and once squeezelite has let go of the device Roon is
    told to play again, because its first attempt found the device busy;
  - the Lyrion player starts while Roon is the active source → the Roon zone
    is paused.

State: /etc/hifi-player/roon.json — the pairing token Roon issued, the Roon
Server it belongs to, and which Roon output is this box.
"""
import collections
import json
import os
import threading
import time

from hifi_logging import get_logger

log = get_logger('roon-ext')

CONFIG = '/etc/hifi-player/roon.json'
PAGE = 100                  # rows per browse page
_RETRY_DISCOVERY = 10       # seconds between searches for a Roon Server
_RECONNECT_AFTER = 120      # seconds a paired link may stay down before a new search
_DAC_WAIT = 8.0             # squeezelite keeps the device ~5 s after a pause (-C 5)

MAX_ROWS = 5000             # how far a row is searched by name in a list
KEPT_ROWS = 30000           # row names remembered (the kiosk shows up to 5000 per list)
KEPT_LISTS = 256            # lists remembered by id

_KINDS = {'list': 'list', 'action_list': 'play', 'action': 'action', 'header': 'header'}
# what Roon calls the rows of an action list
_ACTIONS = {'play': ('play now',), 'next': ('add next', 'play next'), 'queue': ('queue', 'add to queue')}


class _Copy:
    """One hand-out of a Roon list. Its row keys die with it; `path`, the
    (title, subtitle) of the rows opened from the root to reach it, does not."""
    __slots__ = ('id', 'level', 'path')

    def __init__(self, id, level, path):
        self.id, self.level, self.path = id, level, path


def library_available():
    try:
        import roonapi  # noqa: F401
        return True
    except Exception:
        return False


def _connect(appinfo, token, host, port):
    from roonapi import RoonApi
    return RoonApi(appinfo, token, host, port, blocking_init=False)


def _discover(core_id):
    from roonapi import RoonDiscovery
    finder = RoonDiscovery(core_id)
    try:
        return finder.first()
    finally:
        finder.stop()


def _refill_zones(api):
    """roonapi 0.1.6, started with a token and without waiting, can end up with
    an empty zone table for good: its one-off fetch, sent before the socket is
    up, comes back empty seconds later and overwrites what the subscription
    had delivered meanwhile. Ask again."""
    try:
        zones = api._get_zones()
        if zones:
            api._zones.update(zones)
    except Exception:
        log.exception("could not read the Roon zones")


def pcm_holder(card, proc_asound='/proc/asound'):
    """Name of the process holding a playback stream of ALSA card `card` open
    ('squeezelite', 'RAATServer', ...), or '' when the card is free."""
    base = os.path.join(proc_asound, card if not str(card).isdigit() else 'card%s' % card)
    try:
        pcms = sorted(d for d in os.listdir(base) if d.startswith('pcm') and d.endswith('p'))
    except OSError:
        return ''
    for pcm in pcms:
        try:
            subs = sorted(d for d in os.listdir(os.path.join(base, pcm)) if d.startswith('sub'))
        except OSError:
            continue
        for sub in subs:
            try:
                with open(os.path.join(base, pcm, sub, 'status')) as f:
                    text = f.read()
            except OSError:
                continue
            for line in text.splitlines():
                if line.startswith('owner_pid'):
                    pid = line.split(':', 1)[1].strip()
                    try:
                        with open('/proc/%s/comm' % pid) as f:
                            return f.read().strip() or 'unknown'
                    except OSError:
                        return 'unknown'
    return ''


class RoonLink:
    """The connection to the Roon Server plus the DAC arbiter. Every public
    method is safe to call from any thread and never raises."""

    def __init__(self, name='Osmium', uid='', lms_playing=lambda: False, lms_pause=lambda: None,
                 dac_holder=lambda: '', connect=_connect, discover=_discover,
                 config_path=CONFIG, sleep=time.sleep):
        self._appinfo = {
            # one id per box: two Osmiums on the same Roon Server are two extensions
            'extension_id': 'it.osmiumsound.player' + ('.' + uid if uid else ''),
            'display_name': 'Osmium' if name in ('', 'Osmium') else 'Osmium (%s)' % name,
            'display_version': '1.0',
            'publisher': 'Osmium Sound',
            'email': 'info@osmiumsound.it',
        }
        self._lms_playing = lms_playing
        self._lms_pause = lms_pause
        self._dac_holder = dac_holder
        self._connect = connect
        self._discover = discover
        self._config_path = config_path
        self._sleep = sleep
        self._cfg = self._load()
        self._api = None
        self._lock = threading.RLock()          # _api, _cfg, _last
        self._browse_lock = threading.Lock()    # Roon's browse session is one cursor
        self._next_refill = 0.0
        self._refill = _refill_zones
        self._opened = None                     # (key, the list it opened) of the last row opened
        self._copy_seq = 0
        self._stack = {}                        # level -> the list copy Roon's cursor has there
        self._copies = collections.OrderedDict()    # id -> list copy, the latest ones
        self._names = collections.OrderedDict()     # row key -> (its list copy, title, subtitle, index)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._next_discovery = 0.0
        self._down_since = None
        self._last = 'lms'                      # who played last: 'lms' or 'roon'
        self._roon_started = False              # the zone was seen playing between two ticks
        self._deaf_until = 0.0                  # ignore zone events right after pausing Roon

    # ---- persistence ----

    def _load(self):
        try:
            with open(self._config_path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self._config_path), exist_ok=True)
            tmp = self._config_path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(self._cfg, f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)                # the token is a credential
            os.replace(tmp, self._config_path)
        except Exception:
            log.exception("could not write %s", self._config_path)

    # ---- lifecycle ----

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='roon-link', daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(5)
        self._drop()

    def _drop(self):
        with self._lock:
            api, self._api = self._api, None
            self._down_since = None
        if api is not None:
            try:
                api.stop()
            except Exception:
                pass

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("roon link tick failed")
            self._wake.wait(1.0)
            self._wake.clear()

    def tick(self, now=None):
        """One step of the connection keeper and of the arbiter."""
        now = time.monotonic() if now is None else now
        api = self._api
        if api is None:
            if now < self._next_discovery:
                return
            self._next_discovery = now + _RETRY_DISCOVERY
            host, port = self._discover(self._cfg.get('core_id') or None)
            if not host:
                return
            log.info("Roon Server found at %s:%s", host, port)
            api = self._connect(self._appinfo, self._cfg.get('token') or None, host, port)
            api.register_state_callback(self._on_state)
            with self._lock:
                self._api = api
                self._down_since = None
            return
        if not api.ready:
            # Unpaired, this is simply "waiting for the owner to enable the
            # extension in Roon". Paired, the server is gone or has moved.
            if self._cfg.get('token'):
                if self._down_since is None:
                    self._down_since = now
                elif now - self._down_since > _RECONNECT_AFTER:
                    log.warning("Roon Server unreachable, searching again")
                    self._drop()
            return
        self._down_since = None
        token, core_id = api.token, api.core_id
        if token and (token != self._cfg.get('token') or core_id != self._cfg.get('core_id')):
            with self._lock:
                self._cfg.update(token=token, core_id=core_id)
                self._save()
            log.info("paired with Roon Server %s", api.core_name)
        out = self._output_id()
        if out and now >= self._next_refill and out in (api.outputs or {}) and api.zone_by_output_id(out) is None:
            self._next_refill = now + 5.0
            self._refill(api)
        self._arbitrate()

    # ---- zone ----

    def _ready(self):
        api = self._api
        return api if api is not None and api.ready else None

    def _output_id(self):
        return self._cfg.get('output_id') or ''

    def _zone(self, api=None):
        api = api or self._ready()
        out = self._output_id()
        if api is None or not out:
            return None
        try:
            return api.zone_by_output_id(out)
        except Exception:
            return None

    def set_zone(self, output_id):
        output_id = str(output_id or '')
        api = self._ready()
        if output_id and (api is None or output_id not in (api.outputs or {})):
            return False
        with self._lock:
            self._cfg['output_id'] = output_id
            self._save()
        self._wake.set()
        return True

    # ---- DAC arbitration ----

    @staticmethod
    def _playing(zone):
        return bool(zone) and zone.get('state') in ('playing', 'loading')

    def _free_dac_for_roon(self):
        """Pause the Lyrion player and wait for squeezelite to let go of the
        device. True when Lyrion was playing, i.e. Roon may have hit a busy
        device and needs telling again."""
        self._last = 'roon'
        try:
            if not self._lms_playing():
                return False
            self._lms_pause()
        except Exception:
            log.exception("could not pause the Lyrion player")
            return False
        waited = 0.0
        while waited < _DAC_WAIT and self._dac_holder() == 'squeezelite':
            self._sleep(0.25)
            waited += 0.25
        return True

    def _on_state(self, event, changed_ids):
        # Roon's own thread. A start that fails on a busy device is "playing"
        # for a moment only: a once-a-second look would miss it.
        if event == 'zones_changed' and time.monotonic() >= self._deaf_until \
                and self._playing(self._zone()):
            self._roon_started = True
            self._wake.set()

    def _arbitrate(self):
        api = self._ready()
        zone = self._zone(api)
        if zone is None:
            return
        started, self._roon_started = self._roon_started, False
        if (self._playing(zone) or started) and self._last != 'roon':
            # started from a Roon remote, perhaps while Lyrion had the device
            if self._free_dac_for_roon() and not self._playing(self._zone(api)):
                self._transport(api, 'play')
            return
        if self._last == 'roon':
            try:
                lms = self._lms_playing()
            except Exception:
                lms = False
            if lms:
                self._last = 'lms'
                if self._playing(zone):
                    # events still in flight say "playing": they are not a new start
                    self._deaf_until = time.monotonic() + 3.0
                    # stop, not pause: a paused Roon Bridge keeps the device
                    # for 5 s more, a stopped one lets go at once
                    self._transport(api, 'stop')

    def _transport(self, api, control):
        try:
            api.playback_control(self._output_id(), control)
            return True
        except Exception:
            log.exception("Roon control %s failed", control)
            return False

    # ---- status ----

    def status(self):
        """Link state for the settings page."""
        api = self._api
        ready = bool(api is not None and api.ready)
        st = {'connected': ready, 'found': api is not None,
              'waiting': api is not None and not ready and not self._cfg.get('token'),
              'core': '', 'zones': [], 'zone': self._output_id(), 'zone_name': ''}
        if not ready:
            return st
        try:
            st['core'] = api.core_name or ''
            outputs = api.outputs or {}
            st['zones'] = sorted(({'id': oid, 'name': o.get('display_name') or oid}
                                  for oid, o in outputs.items()), key=lambda z: z['name'].lower())
            st['zone_name'] = (outputs.get(st['zone']) or {}).get('display_name') or ''
        except Exception:
            log.exception("roon status failed")
        return st

    def now(self):
        """What the Osmium zone is playing, shaped for the kiosk's player.
        `active` says Roon (not Lyrion) is the source on screen."""
        out = {'active': False, 'state': 'stop', 'title': '', 'artist': '', 'album': '',
               'image': '', 'elapsed': 0, 'duration': 0, 'volume': None, 'muted': False,
               'can_seek': False, 'can_prev': False, 'can_next': False,
               'shuffle': False, 'repeat': 'off', 'linked': False, 'zone': ''}
        api = self._ready()
        out['linked'] = api is not None and bool(self._output_id())
        zone = self._zone(api)
        if zone is None:
            return out
        try:
            out['zone'] = zone.get('display_name') or ''     # named in the kiosk's player picker
            np = zone.get('now_playing') or {}
            lines = np.get('three_line') or {}
            state = zone.get('state') or 'stopped'
            out['state'] = 'play' if state in ('playing', 'loading') else ('pause' if state == 'paused' else 'stop')
            out['title'] = lines.get('line1') or ''
            out['artist'] = lines.get('line2') or ''
            out['album'] = lines.get('line3') or ''
            if np.get('image_key'):
                out['image'] = api.get_image(np['image_key'], 'fit', 600, 600)
            seek = zone.get('seek_position')
            out['elapsed'] = int(seek if seek is not None else (np.get('seek_position') or 0))
            out['duration'] = int(np.get('length') or 0)
            out['can_seek'] = bool(zone.get('is_seek_allowed'))
            out['can_prev'] = bool(zone.get('is_previous_allowed'))
            out['can_next'] = bool(zone.get('is_next_allowed'))
            settings = zone.get('settings') or {}
            out['shuffle'] = bool(settings.get('shuffle'))
            out['repeat'] = {'loop': 'all', 'loop_one': 'one'}.get(settings.get('loop'), 'off')
            vol = self._volume(zone)
            if vol:
                span = (vol.get('max') or 0) - (vol.get('min') or 0)
                if span > 0 and vol.get('value') is not None:
                    out['volume'] = int(round((vol['value'] - vol['min']) * 100.0 / span))
                out['muted'] = bool(vol.get('is_muted'))
            out['active'] = self._last == 'roon' and bool(np) and out['state'] != 'stop'
        except Exception:
            log.exception("roon now-playing failed")
        return out

    def _volume(self, zone):
        for o in zone.get('outputs') or []:
            if o.get('output_id') == self._output_id():
                return o.get('volume')
        return None

    # ---- transport ----

    def control(self, action, value=None):
        api = self._ready()
        zone = self._zone(api)
        if zone is None:
            return False
        out = self._output_id()
        try:
            if action in ('play', 'playpause') and not self._playing(zone):
                self._free_dac_for_roon()
                api.playback_control(out, 'play')
            elif action in ('pause', 'playpause'):
                api.playback_control(out, 'pause')
            elif action in ('next', 'previous', 'stop'):
                api.playback_control(out, action)
            elif action == 'seek':
                api.seek(out, max(0, int(float(value or 0))), 'absolute')
            elif action == 'volume':
                vol = self._volume(zone)
                if not vol or vol.get('min') is None or vol.get('max') is None:
                    return False
                pct = max(0.0, min(100.0, float(value or 0)))
                raw = vol['min'] + (vol['max'] - vol['min']) * pct / 100.0
                raw = int(round(raw))
                done = api.change_volume_raw(out, raw, 'absolute')
                if done is None:
                    # roonapi refuses ("fixed volume") when its own table of
                    # outputs has no volume for this one, which happens when
                    # it reconnects with a token; the zone knows better
                    done = api._request('com.roonlabs.transport:2/change_volume',
                                        {'output_id': out, 'how': 'absolute', 'value': raw})
                return 'Success' in str(done)
            elif action == 'mute':
                api.mute(out, bool(value))
            elif action == 'shuffle':
                api.shuffle(out, bool(value))
            elif action == 'repeat':
                api.repeat(out, {'all': 'loop', 'one': 'loop_one'}.get(value, 'disabled'))
            elif action != 'play':
                return False
            return True
        except Exception:
            log.exception("Roon control %s failed", action)
            return False
        finally:
            self._wake.set()

    # ---- browse ----

    # Roon's browse session is one cursor per extension, and row keys are only
    # good for the copy of a list they came with: pop_all, refresh_list and
    # opening a row hand out new keys, while popping back to a list keeps its
    # old ones. Roon also forgets the whole session now and then. What does
    # not change is the names, so every row handed to the kiosk is remembered
    # with its title and the titles that lead to its list: a key that Roon no
    # longer takes is found again by walking those names from the root, and
    # the kiosk never notices. 'stale' is left for a row that is really gone.

    def _browse(self, api, **opts):
        opts.update(hierarchy='browse', zone_or_output_id=self._output_id())
        r = api.browse_browse(opts)
        return r if isinstance(r, dict) else {}     # errors come as a bare string ("… InvalidItemKey")

    @staticmethod
    def _list(r):
        lst = r.get('list')
        return lst if r.get('action') == 'list' and lst is not None else None

    def _trim(self, level):
        for lv in [x for x in self._stack if x > level]:
            del self._stack[lv]

    def _goto(self, api, level):
        """Bring Roon's browse cursor back to list `level` without touching
        that list's keys; its header, or None when the session is gone."""
        lst = self._list(self._browse(api, pop_levels=0))
        cur = None if lst is None else int(lst.get('level') or 0)
        if cur is None or cur < level:
            return None
        if cur > level:
            lst = self._list(self._browse(api, pop_levels=cur - level))
        if lst is not None:
            self._trim(level)
        return lst

    def _new_copy(self, lst, path):
        """Note the list Roon just handed out: it replaces whatever was at its level and below."""
        self._copy_seq += 1
        copy = _Copy(self._copy_seq, int(lst.get('level') or 0), tuple(path))
        self._trim(copy.level - 1)
        self._stack[copy.level] = copy
        self._copies[copy.id] = copy
        while len(self._copies) > KEPT_LISTS:
            self._copies.popitem(last=False)
        return copy

    def _items(self, api, offset, count):
        r = api.browse_load({'hierarchy': 'browse', 'offset': offset, 'count': count}) or {}
        return r.get('items') or []

    def _rows(self, api, offset, count, copy=None):
        """Rows of the list under the cursor; with `copy`, remembered as rows of that list."""
        rows = []
        for i, it in enumerate(self._items(api, offset, count)):
            if it.get('input_prompt'):
                continue                        # search boxes: not offered on the kiosk yet
            key = it.get('item_key') or ''
            kind = _KINDS.get(it.get('hint'), 'list' if key else 'header')
            image = api.get_image(it['image_key'], 'fit', 300, 300) if it.get('image_key') else ''
            row = {'title': it.get('title') or '', 'subtitle': it.get('subtitle') or '',
                   'image': image, 'key': key, 'kind': kind}
            rows.append(row)
            if copy is not None and key:
                self._names[key] = (copy, row['title'], row['subtitle'], offset + i)
        while len(self._names) > KEPT_ROWS:
            self._names.popitem(last=False)
        return rows

    def _find(self, api, title, subtitle, index=None):
        """Key of the row called `title` in the list under the cursor: where it
        was last seen first, then the whole list (same subtitle preferred)."""
        if index is not None:
            for it in self._items(api, index, 1):
                if (it.get('title') or '') == title and (it.get('subtitle') or '') == subtitle and it.get('item_key'):
                    return it['item_key']
        same_title = ''
        for offset in range(0, MAX_ROWS, PAGE):
            items = self._items(api, offset, PAGE)
            for it in items:
                if (it.get('title') or '') != title or not it.get('item_key') or it.get('input_prompt'):
                    continue
                if (it.get('subtitle') or '') == subtitle:
                    return it['item_key']
                same_title = same_title or it['item_key']
            if len(items) < PAGE:
                break
        return same_title

    def _walk(self, api, path):
        """Put the cursor on the list reached by opening the rows named in
        `path` ((title, subtitle), from the root), starting from the deepest
        list on that way Roon still has. → (list header, its copy) or None."""
        path = tuple(path)
        lst = start = None
        for level in sorted(self._stack, reverse=True):
            copy = self._stack[level]
            if copy.path == path[:len(copy.path)]:
                lst = self._goto(api, level)
                start = copy
                break
        if lst is None:
            self._stack.clear()
            lst = self._list(self._browse(api, pop_all=True))
            if lst is None:
                return None
            start = self._new_copy(lst, ())
        for title, subtitle in path[len(start.path):]:
            key = self._find(api, title, subtitle)
            lst = self._list(self._browse(api, item_key=key)) if key else None
            if lst is None:
                return None
            start = self._new_copy(lst, start.path + ((title, subtitle),))
        return lst, start

    def _show(self, api, copy):
        """The cursor on a list handed out before: popped back to, or walked to again."""
        if self._stack.get(copy.level) is copy:
            lst = self._goto(api, copy.level)
            if lst is not None:
                return lst, copy
        return self._walk(api, copy.path)

    def _open_row(self, api, key='', path=None):
        """Open a row: the one with this key, or the last one named in `path`.
        → (Roon's answer, the copy of the list the row is in, (title, subtitle)),
        or None when the row cannot be found any more."""
        if path is not None:
            if not path:
                return None
            copy, (title, subtitle), index, parent = None, path[-1], None, tuple(path[:-1])
        else:
            row = self._names.get(key)
            if row is None:
                return None
            copy, title, subtitle, index = row
            parent = copy.path
        if copy is not None and self._stack.get(copy.level) is copy and self._goto(api, copy.level) is not None:
            r = self._browse(api, item_key=key)
            if r:
                return r, copy, (title, subtitle)
            self._stack.clear()                 # Roon no longer knows that list: its session started over
        got = self._walk(api, parent)
        if got is None:
            return None
        found = self._find(api, title, subtitle, index)
        r = self._browse(api, item_key=found) if found else {}
        return (r, got[1], (title, subtitle)) if r else None

    @staticmethod
    def _path(path):
        """A path as the kiosk sends it back ([[title, subtitle], …]), or None."""
        try:
            return None if path is None else tuple((str(t), str(s)) for t, s in path)
        except (TypeError, ValueError):
            return ()

    def browse(self, key='', level=0, offset=0, count=PAGE, list_id=0, path=None):
        """List a level of the Roon library. With `key`: open that row. With
        `list_id`: a list handed out before (its further pages, or showing it
        again). With `path`: the list reached by those row names from the
        root. Otherwise list `level` as the cursor has it (0 = the root, afresh).
        Answers {ok, title, subtitle, image, level, total, offset, items, list,
        path, album} or {ok: False, code}: 'offline', 'noZone', 'stale' (that
        row or list is gone: go back to the root)."""
        api = self._ready()
        if api is None:
            return {'ok': False, 'code': 'offline'}
        if not self._output_id():
            return {'ok': False, 'code': 'noZone'}
        level, offset = max(0, int(level or 0)), max(0, int(offset or 0))
        count = max(1, min(200, int(count or PAGE)))
        path = self._path(path)
        with self._browse_lock:
            try:
                got = None
                if path is not None:
                    got = self._walk(api, path)
                elif list_id:
                    copy = self._copies.get(int(list_id))
                    got = None if copy is None else self._show(api, copy)
                elif key:
                    if offset and self._opened and self._opened[0] == key:
                        got = self._show(api, self._opened[1])      # a further page of the list just opened
                    else:
                        opened = self._open_row(api, key=key)
                        lst = None if opened is None else self._list(opened[0])
                        if lst is not None:
                            got = lst, self._new_copy(lst, opened[1].path + (opened[2],))
                            self._opened = (key, got[1])
                elif level == 0:
                    self._opened = None
                    self._stack.clear()
                    lst = self._list(self._browse(api, pop_all=True))
                    got = None if lst is None else (lst, self._new_copy(lst, ()))
                elif level in self._stack:
                    got = self._show(api, self._stack[level])
                if got is None:
                    return {'ok': False, 'code': 'stale'}
                lst, copy = got
                rows = self._rows(api, offset, count, copy)
                image = api.get_image(lst['image_key'], 'fit', 600, 600) if lst.get('image_key') else ''
                # an album or a playlist: a cover, "Play Album" first, then nothing but tracks
                album = bool(image and not offset and len(rows) > 1 and all(r['kind'] == 'play' for r in rows))
                return {'ok': True, 'title': lst.get('title') or '', 'subtitle': lst.get('subtitle') or '',
                        'image': image, 'level': copy.level, 'total': int(lst.get('count') or 0),
                        'offset': offset, 'items': rows, 'list': copy.id,
                        'path': [list(p) for p in copy.path], 'album': album}
            except Exception:
                log.exception("roon browse failed")
                return {'ok': False, 'code': 'stale'}

    @staticmethod
    def _pick_action(rows, action):
        """The row of an action list that does `action` ('play', 'next', 'queue')."""
        acts = [x for x in rows if x['kind'] == 'action' and x['key']]
        for x in acts:
            if x['title'].strip().lower() in _ACTIONS[action]:
                return x
        if action == 'play':
            return acts[0] if acts else None
        # other wording: Roon's own order is Play Now, Add Next, Queue, Start Radio
        return acts[{'next': 1, 'queue': 2}[action]] if len(acts) >= 4 else None

    def play(self, key='', level=0, action='play', path=None):
        """Play a row on the Osmium zone: the one with this `key`, or the last
        one named in `path`. `action`: 'play' (now), 'next' or 'queue'. The
        browse cursor is left on the row's list, so the kiosk's view stays valid."""
        api = self._ready()
        if api is None:
            return {'ok': False, 'code': 'offline'}
        if not self._output_id():
            return {'ok': False, 'code': 'noZone'}
        action = action if action in _ACTIONS else 'play'
        path = self._path(path)
        with self._browse_lock:
            try:
                opened = self._open_row(api, key=key, path=path)
                if opened is None:
                    return {'ok': False, 'code': 'stale'}
                r, home = opened[0], opened[1]
                if action == 'play':
                    self._free_dac_for_roon()
                done = False
                for _ in range(2):              # the row → its actions → "Play Now"
                    lst = self._list(r)
                    if lst is None:
                        break
                    rows = self._rows(api, 0, 20)
                    firing = lst.get('hint') == 'action_list'
                    if firing:
                        step = self._pick_action(rows, action)
                    else:                       # an album, a playlist…: its "Play …" row comes first
                        step = next((x for x in rows[:3] if x['kind'] == 'play' and x['key']), None)
                    if step is None:
                        break
                    r = self._browse(api, item_key=step['key'])
                    if firing:                  # Roon answers with the list it fell back to, or a message
                        done = bool(r) and not r.get('is_error')
                        break
                self._goto(api, home.level)
                return {'ok': True} if done else {'ok': False, 'code': 'notPlayable'}
            except Exception:
                log.exception("roon play failed")
                return {'ok': False, 'code': 'stale'}
            finally:
                self._wake.set()
