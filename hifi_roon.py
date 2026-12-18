"""Roon Bridge — optional, makes this unit show up in Roon as an audio zone.

Roon Bridge is Roon Labs' own closed endpoint daemon. It is NOT part of the
image: Roon asks distributions not to redistribute its builds, so the tarball
is downloaded from Roon's server the first time the owner turns the switch on
and unpacked onto /data, where the Bridge can also keep itself up to date
(the official installer targets /opt, which is read-only here).

State:
  /etc/hifi-player/roon-enabled        the owner's choice (present = on). It is
                                       a file, not `systemctl enable`, because
                                       unit enablement does not survive an A/B
                                       image swap while /etc/hifi-player does.
  /var/lib/hifi-player/roon/RoonBridge the unpacked Bridge
  /var/lib/hifi-player/roon/data       its identity and settings (ROON_DATAROOT)

roonbridge.service is enabled in the image and gated on both paths with
ConditionPathExists, so it starts at boot only when the switch is on and the
Bridge is there.

The Bridge opens the ALSA DAC itself, like squeezelite: one of the two plays
at a time. Nothing here arbitrates that yet.
"""
import os
import platform
import shutil
import subprocess
import tarfile
import threading
import urllib.request

from hifi_logging import get_logger

log = get_logger('roon')

ROON_DIR = '/var/lib/hifi-player/roon'
BRIDGE_DIR = os.path.join(ROON_DIR, 'RoonBridge')
DATA_DIR = os.path.join(ROON_DIR, 'data')
ENABLED_FILE = '/etc/hifi-player/roon-enabled'
UNIT = 'roonbridge.service'

# Roon publishes one rolling build per architecture at a fixed address (the
# Bridge updates itself afterwards), so there is no version or checksum to pin:
# the guarantee is HTTPS to Roon's own host.
_BASE_URL = 'https://download.roonlabs.net/builds/'
_PACKAGES = {
    'x86_64': 'RoonBridge_linuxx64.tar.bz2',
    'aarch64': 'RoonBridge_linuxarmv8.tar.bz2',
}
_MAX_BYTES = 200 * 1024 * 1024      # the tarball is ~14 MB; refuse anything absurd

_lock = threading.Lock()
_job = {'running': False, 'progress': 0, 'error': ''}


def package_url():
    """Download address for this machine, or '' on an unsupported architecture."""
    name = _PACKAGES.get(platform.machine())
    return _BASE_URL + name if name else ''


def installed():
    return os.path.isfile(os.path.join(BRIDGE_DIR, 'start.sh'))


def version():
    """Human version of the unpacked Bridge ("2.71 (build 1683)"), or ''."""
    try:
        with open(os.path.join(BRIDGE_DIR, 'VERSION')) as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
        text = lines[1] if len(lines) > 1 else (lines[0] if lines else '')
        return text.replace(' production', '')
    except Exception:
        return ''


def enabled():
    return os.path.exists(ENABLED_FILE)


def _unit_exists():
    try:
        r = subprocess.run(['systemctl', 'list-unit-files', UNIT],
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0 and UNIT in (r.stdout or '')
    except Exception:
        return False


def _running():
    try:
        r = subprocess.run(['systemctl', 'is-active', UNIT],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == 'active'
    except Exception:
        return False


def available():
    """The image carries the unit and Roon builds a Bridge for this CPU."""
    return bool(package_url()) and _unit_exists()


def status():
    with _lock:
        job = dict(_job)
    return {'available': available(), 'enabled': enabled(), 'installed': installed(),
            'running': _running(), 'version': version(),
            'installing': job['running'], 'progress': job['progress'], 'error': job['error']}


def _write_enabled(on):
    try:
        if on:
            os.makedirs(os.path.dirname(ENABLED_FILE), exist_ok=True)
            tmp = ENABLED_FILE + '.tmp'
            with open(tmp, 'w') as f:
                f.write('1\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, ENABLED_FILE)
        elif os.path.exists(ENABLED_FILE):
            os.unlink(ENABLED_FILE)
        return True
    except Exception:
        log.exception("could not write %s", ENABLED_FILE)
        return False


def _systemctl(action):
    try:
        r = subprocess.run(['systemctl', action, UNIT], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            log.error("systemctl %s %s failed: %s", action, UNIT, (r.stderr or '').strip())
        return r.returncode == 0
    except Exception:
        log.exception("systemctl %s %s failed", action, UNIT)
        return False


def _download(url, dest, on_progress):
    # Roon's host answers 403 to Python's default "Python-urllib" agent.
    req = urllib.request.Request(url, headers={'User-Agent': 'Osmium'})
    with urllib.request.urlopen(req, timeout=30) as resp, open(dest, 'wb') as out:
        total = int(resp.headers.get('Content-Length') or 0)
        if total > _MAX_BYTES:
            raise ValueError('package too large: %d bytes' % total)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            done += len(chunk)
            if done > _MAX_BYTES:
                raise ValueError('package too large')
            out.write(chunk)
            if total:
                on_progress(min(90, done * 90 // total))
        if total and done != total:
            raise IOError('short download: %d of %d bytes' % (done, total))


def install_bridge(on_progress=lambda pct: None, url=None):
    """Download and unpack the Bridge into BRIDGE_DIR. Raises on failure and
    leaves any previous install untouched until the new one is complete."""
    url = url or package_url()
    if not url:
        raise RuntimeError('unsupported architecture: ' + platform.machine())
    os.makedirs(ROON_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    pkg = os.path.join(ROON_DIR, '.download.tmp')
    stage = os.path.join(ROON_DIR, '.install.tmp')
    old = os.path.join(ROON_DIR, '.old.tmp')
    for p in (stage, old):
        shutil.rmtree(p, ignore_errors=True)
    try:
        _download(url, pkg, on_progress)
        os.makedirs(stage)
        with tarfile.open(pkg, 'r:bz2') as tar:
            tar.extractall(stage, filter='tar')     # no absolute paths, no escapes; keeps the exec bits
        on_progress(97)
        new = os.path.join(stage, 'RoonBridge')
        if not os.path.isfile(os.path.join(new, 'start.sh')):
            raise IOError('unexpected package layout')
        if os.path.exists(BRIDGE_DIR):
            os.rename(BRIDGE_DIR, old)
        os.rename(new, BRIDGE_DIR)
        on_progress(100)
    finally:
        for p in (stage, old):
            shutil.rmtree(p, ignore_errors=True)
        try:
            os.unlink(pkg)
        except OSError:
            pass


def _install_then_start():
    def progress(pct):
        with _lock:
            _job['progress'] = pct
    error = ''
    try:
        install_bridge(progress)
    except Exception as e:
        log.exception("Roon Bridge install failed")
        error = str(e) or e.__class__.__name__
    if error:
        _write_enabled(False)       # the switch must not stay on with nothing behind it
    elif enabled():                 # still wanted: the owner may have switched it off meanwhile
        if not _systemctl('restart'):
            error = 'start failed'
            _write_enabled(False)
    with _lock:
        _job.update(running=False, error=error)


def set_enabled(on):
    """Turn the Bridge on or off, live and persisted. Turning it on the first
    time starts the download in the background and returns at once with
    installing=True: poll status() for progress and the outcome.
    Returns (ok, code): code is '' or one of 'unavailable', 'writeFailed',
    'startFailed'."""
    if not on:
        ok = _write_enabled(False)
        _systemctl('stop')
        return (True, '') if ok else (False, 'writeFailed')
    if not available():
        return False, 'unavailable'
    if not _write_enabled(True):
        return False, 'writeFailed'
    if installed():
        if _systemctl('restart'):
            return True, ''
        _write_enabled(False)
        return False, 'startFailed'
    with _lock:
        if not _job['running']:
            _job.update(running=True, progress=0, error='')
            threading.Thread(target=_install_then_start, name='roon-install', daemon=True).start()
    return True, ''
