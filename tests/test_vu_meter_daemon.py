"""Tests for vu_meter_daemon.py's reading of squeezelite's visualiser segment,
against a fake /dev/shm file built with squeezelite's real vis_t layout
(output_vis.c, x86-64 glibc): a 56-byte pthread_rwlock_t, then
u32 buf_size @56, u32 buf_index @60, bool running @64, u32 rate @68,
time_t updated @72 and s16_t buffer[16384] @80. buf_index counts s16 samples.

Both the numpy path (what the image runs) and the pure-Python fallback are
exercised; the numpy cases are skipped where numpy isn't installed.

Run with:  python tests/test_vu_meter_daemon.py
"""
import math
import os
import shutil
import struct
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

# The WebSocket server isn't under test; the daemon only needs the name at import.
sys.modules.setdefault('websockets', types.ModuleType('websockets'))

import vu_meter_daemon as vu  # noqa: E402

VIS_BUF_SIZE = 16384
HEADER = 80
NP = vu.np


def write_segment(path, buffer, buf_index, rate=44100, running=True):
    """A vis_t exactly as squeezelite lays it out on x86-64."""
    assert len(buffer) == VIS_BUF_SIZE
    header = bytes(56) + struct.pack('<IIB3xIq', VIS_BUF_SIZE, buf_index, running, rate, 0)
    assert len(header) == HEADER
    with open(path, 'wb') as f:
        f.write(header + struct.pack(f'<{VIS_BUF_SIZE}h', *buffer))


def vis_export(buffer, buf_index, frames):
    """output_vis.c's _vis_export: write (L, R) s32 frames as their top 16 bits
    at buf_index, wrapping at VIS_BUF_SIZE. Returns the new buf_index."""
    i = buf_index
    for left, right in frames:
        buffer[i] = struct.unpack('<h', struct.pack('<H', (left >> 16) & 0xFFFF))[0]
        buffer[i + 1] = struct.unpack('<h', struct.pack('<H', (right >> 16) & 0xFFFF))[0]
        i += 2
        if i == VIS_BUF_SIZE:
            i = 0
    return i


def sdm(signal):
    """Second-order delta-sigma modulator: floats in [-1, 1] -> bits {0, 1}."""
    v1 = v2 = 0.0
    y = 1.0
    out = []
    for s in signal:
        v1 += s - y
        v2 += v1 - y
        y = 1.0 if v2 >= 0 else -1.0
        out.append(1 if y > 0 else 0)
    return out


def dsd_u32_words(bits):
    """dsd.c's DSD_U32 packing: four bytes per word, oldest bit in the MSB."""
    words = []
    for w in range(len(bits) // 32):
        val = 0
        for b in bits[w * 32:(w + 1) * 32]:
            val = (val << 1) | b
        words.append(struct.unpack('<i', struct.pack('<I', val))[0])
    return words


class VisSegmentTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hifi-vu-daemon-test-')
        self.path = os.path.join(self.tmp, 'squeezelite-00:11:22:33:44:55')
        self._glob = vu.glob.glob
        vu.glob.glob = lambda pattern: [self.path]
        self.viz = None

    def tearDown(self):
        vu.glob.glob = self._glob
        vu.np = NP
        if self.viz is not None:
            self.viz.disconnect()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def levels(self, buffer, buf_index, rate=44100, numpy=True):
        if numpy and NP is None:
            self.skipTest('numpy not installed')
        vu.np = NP if numpy else None
        if self.viz is not None:
            self.viz.disconnect()
        write_segment(self.path, buffer, buf_index, rate)
        if self.viz is None:
            self.viz = vu.SqueezeliteVisualizer()
        return self.viz.read_audio_data()

    # -- buf_index is a sample index ------------------------------------

    def test_layout_detected(self):
        self.levels([0] * VIS_BUF_SIZE, 4096, numpy=False)
        self.assertEqual(self.viz.buffer_offset, HEADER)
        self.assertEqual(self.viz.index_offset, 60)
        self.assertEqual(self.viz.buf_size, VIS_BUF_SIZE)
        self.assertEqual(self.viz._read_rate(), 44100)

    def _latest_only(self, buf_index, numpy):
        """Only the 512 frames just before buf_index carry signal, left only;
        everything else in the ring is silence."""
        buffer = [0] * VIS_BUF_SIZE
        start = (buf_index - 1024) % VIS_BUF_SIZE
        frames = [(int(0.9 * 2147483647 * math.sin(2 * math.pi * n / 64)), 0) for n in range(512)]
        self.assertEqual(vis_export(buffer, start, frames), buf_index)
        return self.levels(buffer, buf_index, numpy=numpy)

    def _assert_left_only(self, left, right):
        self.assertTrue(all(lv > 80 for lv in left), left)
        self.assertEqual(right, [0] * len(right))

    def test_reads_newest_samples(self):
        # The old byte-offset reading looked at samples 3000-4024 here: silence.
        for numpy in (True, False):
            with self.subTest(numpy=numpy):
                self._assert_left_only(*self._latest_only(8048, numpy))

    def test_window_never_swaps_channels(self):
        # 6002 - 2048 bytes = sample 1977, an R slot: the old reading swapped L and R.
        for buf_index in (6002, 6004, 9998, 16382):
            for numpy in (True, False):
                with self.subTest(buf_index=buf_index, numpy=numpy):
                    self._assert_left_only(*self._latest_only(buf_index, numpy))

    def test_window_wraps_around_the_ring(self):
        for buf_index in (0, 2, 200, 1022):
            for numpy in (True, False):
                with self.subTest(buf_index=buf_index, numpy=numpy):
                    self._assert_left_only(*self._latest_only(buf_index, numpy))

    def test_out_of_range_index_reads_as_silence(self):
        buffer = [20000] * VIS_BUF_SIZE
        left, right = self.levels(buffer, VIS_BUF_SIZE + 2, numpy=False)
        self.assertEqual(left + right, [0] * 32)

    # -- native DSD ------------------------------------------------------

    def _dsd(self, amplitude, frames=512):
        bits = sdm([amplitude * math.sin(2 * math.pi * 1000 * n / 2822400)
                    for n in range(frames * 32)])
        words = dsd_u32_words(bits)
        buffer = [0] * VIS_BUF_SIZE
        idx = vis_export(buffer, 4000, list(zip(words, words)))
        return buffer, idx

    def test_native_dsd_silence_reads_as_silence(self):
        # dsd.c pads with 0x69 bytes: as PCM, a constant -1.7 dBFS on both needles.
        buffer = [0x6969] * VIS_BUF_SIZE
        for numpy in (True, False):
            with self.subTest(numpy=numpy):
                left, right = self.levels(buffer, 6000, rate=88200, numpy=numpy)
                self.assertEqual(left + right, [0] * 32)
                self.viz._native_dsd_rate = None

    def test_native_dsd_is_decoded_not_read_as_pcm(self):
        loud, idx = self._dsd(0.5)
        quiet, _ = self._dsd(0.003)
        for numpy in (True, False):
            with self.subTest(numpy=numpy):
                vu.np = NP if numpy else None
                # As PCM these are near full scale whatever the music does.
                raw = self.viz_pcm_levels(quiet, idx)
                self.assertGreater(min(raw[0]), 90)
                # Quiet first, so it is recognised without the hysteresis.
                quiet_l, quiet_r = self.levels(quiet, idx, rate=88200, numpy=numpy)
                self.assertEqual(self.viz._native_dsd_rate, 88200)
                loud_l, loud_r = self.levels(loud, idx, rate=88200, numpy=numpy)
                self.assertEqual(self.viz._native_dsd_rate, 88200)
                # A coarse level: loud at the top, -50 dB well below it.
                self.assertGreater(min(loud_l), 90)
                self.assertEqual(loud_l, loud_r)
                self.assertLess(sum(quiet_l) / len(quiet_l), 50)
                self.assertGreater(sum(loud_l) / 16, sum(quiet_l) / 16 + 40)
                self.viz._native_dsd_rate = None

    def viz_pcm_levels(self, buffer, buf_index):
        viz = vu.SqueezeliteVisualizer()
        values = [buffer[(buf_index - 1024 + i) % VIS_BUF_SIZE] for i in range(1024)]
        return viz._stereo_levels_from_values_py(values)

    def test_hires_pcm_stays_pcm(self):
        for freq in (1000, 10000):
            frames = [(int(0.9 * 2147483647 * math.sin(2 * math.pi * freq * n / 88200)),) * 2
                      for n in range(512)]
            buffer = [0] * VIS_BUF_SIZE
            idx = vis_export(buffer, 3000, frames)
            for numpy in (True, False):
                with self.subTest(freq=freq, numpy=numpy):
                    left, right = self.levels(buffer, idx, rate=88200, numpy=numpy)
                    self.assertIsNone(self.viz._native_dsd_rate)
                    expected = self.viz_pcm_levels(buffer, idx)[0]
                    for got, want in zip(left, expected):
                        self.assertAlmostEqual(got, want, delta=1)

    def test_dsd_check_skipped_at_cd_rates(self):
        # White noise at 44.1 kHz would pass the statistics; the rate gate stops it.
        import random
        rnd = random.Random(7)
        buffer = [rnd.randint(-30000, 30000) for _ in range(VIS_BUF_SIZE)]
        for numpy in (True, False):
            with self.subTest(numpy=numpy):
                left, right = self.levels(buffer, 6000, rate=44100, numpy=numpy)
                self.assertIsNone(self.viz._native_dsd_rate)
                self.assertGreater(min(left), 90)

    def test_dop_still_decoded(self):
        # DoP: update_dop writes the 0x05/0xFA marker into bits 24-31 in place
        # before _vis_export, so entries are marker<<8 | first DSD byte.
        buffer = [0] * VIS_BUF_SIZE
        for i in range(0, VIS_BUF_SIZE, 2):
            marker = 0x05 if (i // 2) % 2 == 0 else 0xFA
            buffer[i] = buffer[i + 1] = struct.unpack('<h', struct.pack('<H', marker << 8 | 0x69))[0]
        for numpy in (True, False):
            with self.subTest(numpy=numpy):
                left, right = self.levels(buffer, 6000, rate=176400, numpy=numpy)
                self.assertEqual(left + right, [0] * 32)
                self.assertIsNone(self.viz._native_dsd_rate)

    # -- spectrum for the Now Playing scenes (numpy only) ------------------

    @staticmethod
    def _band_of(freq):
        n = vu.SqueezeliteVisualizer.SPECTRUM_BANDS
        return int(math.log(freq / 40.0) / math.log(16000.0 / 40.0) * n)

    def _sine(self, freq, rate, amp=0.5, right=True):
        """A ring full of one sine (R silent if not `right`), newest at 6000."""
        buffer = [0] * VIS_BUF_SIZE
        peak = amp * 2147483647
        frames = [(int(peak * math.sin(2 * math.pi * freq * n / rate)),) * 2
                  for n in range(VIS_BUF_SIZE // 2)]
        if not right:
            frames = [(left, 0) for left, _ in frames]
        idx = vis_export(buffer, 6000, frames)
        self.assertEqual(idx, 6000)
        return buffer, idx

    def spectrum(self, buffer, buf_index, rate=44100):
        if self.viz is not None:
            self.viz.same_index_count = 0     # same index again: not a stall
        self.levels(buffer, buf_index, rate=rate)
        return self.viz.last_spectrum

    def test_spectrum_puts_a_sine_in_its_band(self):
        for rate in (44100, 48000, 96000, 192000):
            for freq in (60, 1000, 9000):
                with self.subTest(rate=rate, freq=freq):
                    spec = self.spectrum(*self._sine(freq, rate), rate=rate)
                    self.assertEqual(len(spec), 16)
                    peak = max(range(16), key=lambda i: spec[i])
                    self.assertEqual(peak, self._band_of(freq))
                    # Far from the tone there is nothing.
                    far = [v for i, v in enumerate(spec) if abs(i - peak) > 2]
                    self.assertEqual(max(far), 0)

    def test_spectrum_shares_the_levels_scale(self):
        # A -6 dBFS sine reads the same in its band as on the needle.
        buffer, idx = self._sine(1000, 44100, amp=0.5)
        left, _ = self.levels(buffer, idx)
        spec = self.viz.last_spectrum
        self.assertAlmostEqual(max(spec), max(left), delta=3)
        quiet = self.spectrum(*self._sine(1000, 44100, amp=0.05))
        self.assertLess(max(quiet), max(spec) - 20)
        self.assertGreater(max(quiet), 0)

    def test_spectrum_keeps_one_sided_and_out_of_phase_content(self):
        both = self.spectrum(*self._sine(1000, 44100))
        one = self.spectrum(*self._sine(1000, 44100, right=False))
        band = self._band_of(1000)
        # half the power: 3 dB down, not gone
        self.assertGreater(one[band], both[band] - 10)
        buffer, idx = self._sine(1000, 44100)
        for i in range(1, VIS_BUF_SIZE, 2):
            buffer[i] = -buffer[i]
        self.assertAlmostEqual(self.spectrum(buffer, idx)[band], both[band], delta=1)

    def test_spectrum_per_channel_splits_left_and_right(self):
        # A tone only on the left: the left spectrum carries it, the right is
        # silent in that band, while the combined (mono) spectrum still shows it.
        band = self._band_of(1000)
        mono = self.spectrum(*self._sine(1000, 44100, right=False))
        self.assertGreater(mono[band], 0)
        left, right = self.viz.last_spectrum_l, self.viz.last_spectrum_r
        self.assertEqual(len(left), 16)
        self.assertEqual(len(right), 16)
        self.assertGreater(left[band], 20)
        self.assertEqual(right[band], 0)
        # A stereo tone (both channels) gives matching per-channel spectra.
        self.spectrum(*self._sine(1000, 44100))
        self.assertEqual(self.viz.last_spectrum_l[band], self.viz.last_spectrum_r[band])

    def test_spectrum_per_channel_cleared_with_the_spectrum(self):
        self.spectrum(*self._sine(1000, 44100))
        self.assertIsNotNone(self.viz.last_spectrum_l)
        self.assertEqual(self.spectrum([0] * VIS_BUF_SIZE, 6000), [0] * 16)
        # silence still yields a (zero) spectrum, so the per-channel ones follow
        self.assertEqual(self.viz.last_spectrum_l, [0] * 16)
        self.assertEqual(self.viz.last_spectrum_r, [0] * 16)

    def test_spectrum_of_silence_is_zero(self):
        self.assertEqual(self.spectrum([0] * VIS_BUF_SIZE, 6000), [0] * 16)

    def test_spectrum_window_wraps_around_the_ring(self):
        buffer, _ = self._sine(1000, 44100)
        want = self.spectrum(buffer, 6000)
        self.assertEqual(self.spectrum(buffer, 100), want)

    def test_no_spectrum_for_dsd(self):
        dop = [0] * VIS_BUF_SIZE
        for i in range(0, VIS_BUF_SIZE, 2):
            marker = 0x05 if (i // 2) % 2 == 0 else 0xFA
            dop[i] = dop[i + 1] = struct.unpack('<h', struct.pack('<H', marker << 8 | 0x69))[0]
        self.assertIsNone(self.spectrum(dop, 6000, rate=176400))
        native, idx = self._dsd(0.5)
        self.assertIsNone(self.spectrum(native, idx, rate=88200))
        self.assertEqual(self.viz._native_dsd_rate, 88200)

    def test_no_spectrum_when_stalled_or_without_numpy(self):
        buffer, idx = self._sine(1000, 44100)
        self.assertIsNotNone(self.spectrum(buffer, idx))
        for _ in range(12):
            left, right = self.viz.read_audio_data()
        self.assertEqual(left + right, [0] * 32)
        self.assertIsNone(self.viz.last_spectrum)
        self.levels(buffer, idx + 2, numpy=False)
        self.assertIsNone(self.viz.last_spectrum)




class DelayLineTest(unittest.TestCase):
    """The meters held back by what PCM to DSD on the player's side adds."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='vudelay-')
        self.path = os.path.join(self.dir, 'latency')
        self.now = 100.0
        self.line = vu.DelayLine(self.path, clock=lambda: self.now)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_no_file_no_delay(self):
        self.assertEqual(self.line.push('a'), 'a')
        self.assertEqual(self.line.push('b'), 'b')

    def test_frames_come_out_late(self):
        with open(self.path, 'w') as f:
            f.write('0.500\n')
        self.assertIsNone(self.line.push('a'))          # nothing due yet
        self.now += 0.3
        self.assertIsNone(self.line.push('b'))
        self.now += 0.25                                 # 'a' is 0.55 s old
        self.assertEqual(self.line.push('c'), 'a')
        self.now += 0.3                                  # 'b' is 0.55 s old, 'c' only 0.3
        self.assertEqual(self.line.push('d'), 'b')
        self.now += 0.1                                  # nothing new due: hold the last one
        self.assertEqual(self.line.push('e'), 'b')

    def test_delay_reread_at_most_once_a_second(self):
        with open(self.path, 'w') as f:
            f.write('0.5\n')
        self.line.push('a')
        os.unlink(self.path)
        self.now += 0.5
        self.assertEqual(self.line.delay(), 0.5)
        self.now += 0.6
        self.assertEqual(self.line.delay(), 0.0)         # the converter stopped
        self.assertEqual(self.line.push('z'), 'z')

    def test_bad_or_huge_values(self):
        with open(self.path, 'w') as f:
            f.write('nonsense')
        self.assertEqual(self.line.delay(), 0.0)
        with open(self.path, 'w') as f:
            f.write('60')
        self.now += 2
        self.assertEqual(self.line.delay(), vu._MAX_DELAY)


class FrameTest(unittest.TestCase):
    """What goes out on the WebSocket."""

    def test_spectrum_is_optional(self):
        import json
        levels = ([1] * 16, [2] * 16)
        plain = json.loads(vu.frame_json(levels, True))
        self.assertEqual(plain, {"levels_l": [1] * 16, "levels_r": [2] * 16, "active": True})
        full = json.loads(vu.frame_json(levels, True, list(range(16))))
        self.assertEqual(full["spectrum"], list(range(16)))
        self.assertEqual(full["levels_l"], [1] * 16)
        # spectrum alone (no per-channel) leaves spectrum_l/_r out
        self.assertNotIn("spectrum_l", full)
        # per-channel spectra carried only when both are present
        lr = json.loads(vu.frame_json(levels, True, list(range(16)),
                                      [2] * 16, [3] * 16))
        self.assertEqual(lr["spectrum_l"], [2] * 16)
        self.assertEqual(lr["spectrum_r"], [3] * 16)

    def test_spectrum_is_delayed_with_its_levels(self):
        tmp = tempfile.mkdtemp(prefix='vudelay-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, 'latency')
        with open(path, 'w') as f:
            f.write('0.5')
        now = [100.0]
        line = vu.DelayLine(path, clock=lambda: now[0])
        first = (([9] * 16, [9] * 16), True, [7] * 16)
        self.assertIsNone(line.push(first))
        now[0] += 0.3
        self.assertIsNone(line.push((([0] * 16, [0] * 16), False, None)))
        now[0] += 0.3
        out = line.push((([0] * 16, [0] * 16), False, None))
        self.assertEqual(out, first)
        self.assertIn('"spectrum": [7, 7', vu.frame_json(*out))


def write_tap_segment(path, buffer, buf_index, rate=44100):
    """The ring osmium-roon-tap writes (roon-tap.c, struct vis)."""
    assert len(buffer) == VIS_BUF_SIZE
    header = struct.pack('<IIIIIIQ', 0x5054524f, 1, VIS_BUF_SIZE, buf_index, 1, rate, 0)
    assert len(header) == 32
    with open(path, 'wb') as f:
        f.write(header + struct.pack(f'<{VIS_BUF_SIZE}h', *buffer))


class RoonTapTest(unittest.TestCase):
    """What Roon Bridge plays, through the ring of the preloaded tap."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hifi-vu-roon-test-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, 'osmium-roon-vis')
        self._glob = vu.glob.glob
        vu.glob.glob = lambda pattern: []          # no squeezelite around
        self.addCleanup(setattr, vu.glob, 'glob', self._glob)

    def _left_only(self):
        buffer = [0] * VIS_BUF_SIZE
        return buffer, vis_export(buffer, 0, [(12000 << 16, 0)] * 2048)

    def test_tap_ring_is_read_like_squeezelite_s(self):
        buffer, index = self._left_only()
        write_tap_segment(self.path, buffer, index, rate=96000)
        viz = vu.SqueezeliteVisualizer(self.path)
        self.addCleanup(viz.disconnect)
        left, right = viz.read_audio_data()
        self.assertEqual((viz.buffer_offset, viz.index_offset), (32, 12))
        self.assertEqual(viz.buf_size, VIS_BUF_SIZE)
        self.assertEqual(viz._read_rate(), 96000)
        self.assertTrue(all(v > 0 for v in left))
        self.assertTrue(all(v == 0 for v in right))

    def test_no_tap_no_levels(self):
        # Roon never played, or an image without the library: nothing to read,
        # and squeezelite's segment is not picked up in its place
        vu.glob.glob = lambda pattern: [os.path.join(self.tmp, 'squeezelite-x')]
        viz = vu.SqueezeliteVisualizer(self.path)
        self.assertIsNone(viz.read_audio_data())
        self.assertIsNone(viz.shm_file)

    def test_stream_follows_roon_when_squeezelite_is_silent(self):
        import asyncio
        import json

        class Closed(Exception):
            pass

        class Socket:
            def __init__(self):
                self.frames = []

            async def send(self, text):
                self.frames.append(json.loads(text))
                if len(self.frames) == 3:
                    raise Closed()

        buffer, index = self._left_only()
        write_tap_segment(self.path, buffer, index)
        saved = (vu.ROON_VIS, vu._FRAME_INTERVAL, getattr(vu.websockets, 'exceptions', None))
        vu.ROON_VIS, vu._FRAME_INTERVAL = self.path, 0
        vu.websockets.exceptions = types.SimpleNamespace(ConnectionClosed=Closed)

        def restore():
            vu.ROON_VIS, vu._FRAME_INTERVAL = saved[0], saved[1]
            if saved[2] is None:
                del vu.websockets.exceptions
            else:
                vu.websockets.exceptions = saved[2]
        self.addCleanup(restore)

        socket = Socket()
        asyncio.run(vu.vu_meter_server(socket))
        self.assertEqual(len(socket.frames), 3)
        for frame in socket.frames:
            self.assertTrue(frame['active'])
            self.assertTrue(all(v > 0 for v in frame['levels_l']))
            if NP is not None:
                self.assertEqual(len(frame['spectrum']), 16)


if __name__ == '__main__':
    unittest.main()
