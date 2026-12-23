import QtQuick

// "Fireplace" Now Playing scene (downloadable anim-store format 1).
//
// A real brick-fireplace PHOTO is the static base, extended offline with more
// wall above the mantle and two framed pictures (fireplace-work/genwall.py): a
// small one with the Osmium Sound logo (baked in) and a square one whose
// opening shows the album cover of the current track. Two renderings of the
// same frame (see fireplace-work/genlight.py): bg.jpg is the dim room with the
// fire low, bg_lit.jpg the same room lit by the fire (warm halo on the firebox
// walls, the surround and the hearth). The lit one is cross-faded over the dim
// one with the overall level, so the firelight breathes with the music. Over
// them burn
// SEVEN flame tongues side by side, laid out like the bars of a spectrum
// analyzer: each one is as tall as its own "band". They are wide enough to
// overlap, a back row of six fills the gaps between them and five low flames
// lick over the front logs, so the pile burns as one fire.
//
// With a host that gives the real spectrum (`spectrum`: 16 bands, 40 Hz to
// 16 kHz) the tongues ARE an analyzer: bass on the left, treble on the right,
// each one following its own group of bands with a fast attack and a slow
// fall. Without it (older firmware, DSD) the list is empty and the bands are
// faked from the stereo level alone (Vu.left / Vu.right, 0..100): a slow
// envelope feeds the centre tongues ("bass"), fast transients the outer ones
// ("treble"), the left half follows L and the right half R, each tongue with
// its own jitter.
//
// The tongue is a pre-rendered sprite (fire_sheet.png, 6x6 grid = 36 frames of
// ONE tongue, see fireplace-work/gentongue.py); every tongue plays the loop
// with its own phase and is stretched to its band height.
//
// AMBIENT BACKGROUND: the kiosk (NpStage) draws the track text and the
// transport controls outside the anim box, so there is no title and no control
// here. Everything lives in ONE scaled stage in photo coordinates (cover-fit),
// so the fire stays on the logs at any resolution.
//
// Performance (weak iGPU, runs all day): ONE ~30 Hz timer, running ONLY while
// something moves. Paused / stopped / hidden settle to low still flames and
// the timer stops. live=false (the Settings still) is drawn once, no timer.
Item {
    id: root

    // ── scene contract inputs (only what this scene uses) ────────────────
    property string assetsBase: ""
    property bool live: true
    property bool active: true
    property bool playing: false
    property bool hasTrack: false
    property url artwork
    property real levelL: 0          // 0..100
    property real levelR: 0
    property var spectrum: []        // 16 bands 0..100, low to high; [] = none
    signal action(string name, var value)

    clip: true

    // ── design space (matches bg.jpg / genwall.py)    ─────────────────
    readonly property real dw: 1618
    readonly property real dh: 910
    // cover-fit: fill the whole box, crop a little on non-16:9 screens
    readonly property real s: Math.max(width / dw, height / dh)

    // tongue sprite sheet: 6x6 grid, 36 frames, 96x210 cells
    readonly property int grid: 6
    readonly property int frames: 36
    readonly property int sheetW: 576
    readonly property int sheetH: 1260

    // the row of tongues (design px, must match gentongue.py)
    readonly property int bandCount: 7
    readonly property real spacing: 40
    readonly property real colW: 128
    readonly property real hMin: 92
    readonly property real hMax: 232
    readonly property real logsCx: 815
    readonly property real baseY: 748          // behind the lower logs

    // ── animation state ──────────────────────────────────────────────────
    property var bands: [0, 0, 0, 0, 0, 0, 0]     // 0..1, shown height
    property var _jit: [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]
    property real _slowL: 0
    property real _slowR: 0
    property real _midL: 0
    property real _midR: 0
    property real glow: restGlow                   // 0..1, firelight on the room
    readonly property real restGlow: 0.22
    property real frameF: 0
    property int frameIdx: 0
    property real lastMs: 0
    readonly property bool ticking: fireTimer.running         // for the dev harness

    readonly property bool wantPlay: active && live && playing && hasTrack

    // ── levels: the kiosk only auto-enables its Vu meter for the built-in
    // cassette scene, so this scene turns Vu on itself while playing and reads
    // the levels (0..100) from it. No host Vu (dev harness): levelL / levelR.
    readonly property bool hasVuHost: typeof Vu !== "undefined"
    readonly property real vuL: hasVuHost ? Vu.left : 0
    readonly property real vuR: hasVuHost ? Vu.right : 0
    property bool vuForced: false
    function _syncVu() {
        if (!hasVuHost) return
        if (active && live && playing && hasTrack) {
            vuForced = true
            if (!Vu.active) Vu.active = true
        } else if (vuForced) {
            vuForced = false
            Vu.active = false
        }
    }
    Connections {
        target: root.hasVuHost ? Vu : null
        ignoreUnknownSignals: true
        function onActiveChanged() {
            if (!Vu.active && root.active && root.live && root.playing && root.hasTrack)
                Vu.active = true
        }
    }

    // the capture harness calls this; nothing to reveal
    function press(which) {}

    function tick() {
        var now = Date.now()
        var dt = lastMs > 0 ? Math.min(0.1, (now - lastMs) / 1000) : 0.033
        lastMs = now

        var L = wantPlay ? Math.min(1, Math.max(levelL, vuL) / 100) : 0
        var R = wantPlay ? Math.min(1, Math.max(levelR, vuR) / 100) : 0
        var kS = 1 - Math.exp(-dt / 0.45), kM = 1 - Math.exp(-dt / 0.12)
        _slowL += (L - _slowL) * kS; _slowR += (R - _slowR) * kS
        _midL += (L - _midL) * kM;   _midR += (R - _midR) * kM
        var trL = Math.max(0, L - _midL), trR = Math.max(0, R - _midR)

        var n = bandCount, half = (n - 1) / 2
        var b = bands.slice(), jit = _jit
        var moving = false, sum = 0
        var spec = spectrum, m = spec ? spec.length : 0
        var real = wantPlay && m >= n
        for (var i = 0; i < n; i++) {
            if (real) {
                // this tongue's share of the bands, the loudest of them; music
                // has less and less energy going up, so the treble gets a lift
                var hi = Math.floor((i + 1) * m / n), v = 0
                for (var k = Math.floor(i * m / n); k < hi; k++) v = Math.max(v, spec[k])
                jit[i] = jit[i] * 0.70 + Math.random() * 0.30
                var t = Math.min(1, Math.pow(v / 100, 0.85) * (1.45 + 1.55 * i / (n - 1)) * (0.82 + 0.36 * jit[i]))
                b[i] += (t - b[i]) * (1 - Math.exp(-dt / (t > b[i] ? 0.035 : 0.20)))
                if (b[i] > 0.01) moving = true
                sum += b[i]
                continue
            }
            var p = (i - half) / half, a = Math.abs(p), wr = (p + 1) / 2
            var raw = L * (1 - wr) + R * wr
            var slow = _slowL * (1 - wr) + _slowR * wr
            var tr = trL * (1 - wr) + trR * wr
            jit[i] = jit[i] * 0.80 + Math.random() * 0.20
            // centre = slow envelope ("bass"), edges = transients ("treble")
            var tgt = (slow * (1 - 0.5 * a) * 0.8 + tr * 3.2 * (0.35 + 0.65 * a))
                      * (0.30 + 1.4 * jit[i]) + raw * 0.12
            tgt = wantPlay ? Math.max(0, Math.min(1, tgt)) : 0
            var tau = tgt > b[i] ? 0.04 : 0.16 + 0.14 * (1 - a)   // fast up, slow down
            b[i] += (tgt - b[i]) * (1 - Math.exp(-dt / tau))
            if (b[i] > 0.01) moving = true
            sum += b[i]
        }
        bands = b

        // firelight on the room follows the whole fire, a touch slower
        var gT = restGlow + (1 - restGlow) * Math.min(1, sum / n * 1.5)
        glow += (gT - glow) * (1 - Math.exp(-dt / 0.10))
        if (Math.abs(glow - restGlow) > 0.01) moving = true

        frameF = (frameF + 24 * dt) % frames
        frameIdx = Math.floor(frameF)

        // everything has come to rest -> low still flames, timer off
        if (!wantPlay && !moving) {
            _rest()
            fireTimer.stop()
        }
    }

    function _rest() {
        bands = [0, 0, 0, 0, 0, 0, 0]; glow = restGlow
        _slowL = 0; _slowR = 0; _midL = 0; _midR = 0; lastMs = 0
    }

    function _restate() {
        _syncVu()
        if (!live || !active) {
            fireTimer.stop()                  // final still pose, no timer
            _rest()
        } else if (!fireTimer.running) {
            lastMs = 0
            fireTimer.start()                 // play, or settle then self-stop
        }
    }

    Component.onCompleted: _restate()
    Component.onDestruction: if (vuForced && hasVuHost) Vu.active = false
    onLiveChanged: _restate()
    onActiveChanged: _restate()
    onPlayingChanged: _restate()
    onHasTrackChanged: _restate()

    Timer { id: fireTimer; interval: 33; repeat: true; running: false; onTriggered: root.tick() }

    // one tongue: a cell of the sheet stretched to w x h, standing on `base`
    component Tongue: Item {
        id: tg
        property real lvl: 0
        property real h: 0
        property real w: 0
        property real base: 0
        property real cx: 0
        property int cell: 0
        x: cx - w / 2; y: base - h
        width: w; height: h
        clip: true
        Image {
            source: root.assetsBase + "fire_sheet.png"
            width: tg.w * root.grid
            height: tg.h * root.grid
            x: -(tg.cell % root.grid) * tg.w
            y: -Math.floor(tg.cell / root.grid) * tg.h
            sourceSize: Qt.size(root.sheetW, root.sheetH)
            smooth: true
        }
    }

    // ── the scaled 1618x910 stage ────────────────────────────────────────
    Item {
        id: stage
        width: root.dw; height: root.dh
        transformOrigin: Item.TopLeft
        scale: root.s
        x: (root.width - root.dw * root.s) / 2
        y: (root.height - root.dh * root.s) / 2

        // the fireplace photo: dim room, and the fire-lit one faded over it
        Image {
            anchors.fill: parent
            source: root.assetsBase + "bg.jpg"
            sourceSize: Qt.size(root.dw, root.dh)
            smooth: true
        }
        Image {
            anchors.fill: parent
            source: root.assetsBase + "bg_lit.jpg"
            sourceSize: Qt.size(root.dw, root.dh)
            smooth: true
            opacity: root.glow
        }

        // the album cover in the square frame over the mantle (the empty
        // frame shows a baked record), shaded like the wall around it
        Item {
            x: 708; y: 61; width: 202; height: 202
            clip: true
            visible: cover.status === Image.Ready
            Image {
                id: cover
                anchors.fill: parent
                source: root.artwork
                sourceSize: Qt.size(404, 404)
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                smooth: true
            }
            Rectangle { anchors.fill: parent; color: "#1a0d04"; opacity: 0.46 - 0.20 * root.glow }
        }

        // a back row of six tongues in the gaps of the main seven, each as
        // tall as its two neighbours: the body of the fire, so the logs
        // behind do not show through between the tongues
        Repeater {
            model: root.bandCount - 1
            Tongue {
                required property int index
                lvl: (root.bands[index] + root.bands[index + 1]) / 2
                h: 70 + 135 * lvl
                w: 118; base: root.baseY - 4
                cell: (root.frameIdx + 17 + index * 7) % root.frames
                cx: root.logsCx + (index - (root.bandCount - 2) / 2) * root.spacing
                opacity: 0.9
            }
        }
        // the seven tongues: one sheet cell each, stretched to the band height
        Repeater {
            model: root.bandCount
            Tongue {
                required property int index
                lvl: root.bands[index]
                h: root.hMin + (root.hMax - root.hMin) * lvl
                w: root.colW; base: root.baseY
                cell: (root.frameIdx + index * 5) % root.frames
                cx: root.logsCx + (index - (root.bandCount - 1) / 2) * root.spacing
                opacity: 0.86 + 0.14 * lvl
            }
        }

        // the front of the log pile (lower logs, split wedges, grate), cut out
        // of both photos and drawn OVER the flames: the fire comes out of the
        // pile instead of standing in front of it
        Image { x: 640; y: 636; source: root.assetsBase + "fg.png" }
        Image { x: 640; y: 636; source: root.assetsBase + "fg_lit.png"; opacity: root.glow }

        // five low flames licking over the front logs
        Repeater {
            model: 5
            Tongue {
                required property int index
                lvl: (root.bands[index] + root.bands[index + 2]) / 2
                h: 38 + 62 * lvl
                w: 74; base: 742
                cell: (root.frameIdx + 3 + index * 8) % root.frames
                cx: root.logsCx + (index - 2) * root.spacing * 1.3
                opacity: 0.8
            }
        }
    }
}
