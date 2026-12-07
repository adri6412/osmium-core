import QtQuick

// "Reel to reel" Now Playing scene (downloadable anim-store format 1).
//
// An open-reel tape deck drawn entirely procedurally (see np-anim/reel.py):
// deck.png is the faceplate (VU scales, knobs, buttons baked in with one light),
// reel.png / pack.png / hub.png (+ the static reel-light.png) are the turning parts. This scene draws ONLY the
// live VU needles over the baked scale, pivoting far below the face so the arc is
// long and shallow (two big meters, bottom-left). The tape counter is printed live. The transport buttons, POWER and the OUTPUT knob are live touch
// zones over the real controls.
//
// The tape really runs: it leaves the supply pack, goes down round the left guide
// roller, along the head block, round the right roller and onto the take-up pack.
// Both reels turn at the same speed and the
// supply shrinks while the take-up grows. Marks drift along the tape at speed v.
//
// Performance (the kiosk runs on a weak iGPU all day): ONE ~30 Hz timer. It
// turns the reels and drives the VU ballistics only while something is moving,
// then stops itself; paused / stopped / off / hidden settle to a final pose and
// the timer is off. live=false (the Settings still) is drawn once, no timer.
Item {
    id: root

    // ── scene contract inputs ────────────────────────────────────────────
    property string assetsBase: ""
    property real devScale: 1
    property bool live: true
    property bool active: true
    property bool playing: false
    property bool hasTrack: false
    property real progress: 0
    property url artwork
    property string mediaKey
    property string title
    property string subtitle
    property string trackTitle
    property string trackArtist
    property real elapsed: 0
    property real duration: 0
    property string trackId
    property real levelL: 0          // 0..100
    property real levelR: 0
    property real volume: 50         // 0..100
    property bool volumeFixed: false
    property bool power: true
    signal action(string name, var value)

    clip: true

    // ── design space (matches deck.png / reel.py) ───────────────────────
    readonly property real dw: 1280
    readonly property real dh: 1211
    readonly property real s: Math.min(width / dw, height / dh)
    readonly property real reelR: 290
    readonly property var reelCx: [336, 941]
    readonly property real reelCy: 312

    // ── animation state ─────────────────────────────────────────────────
    property real angleL: 30          // supply reel rotation, degrees
    property real angleR: 30          // take-up reel rotation, degrees
    property real tapePos: 0         // distance the tape has travelled, px
    property real spinF: 0           // 0..1 eased spin factor (spin-up/down)
    property real nlL: 0             // displayed VU needle level 0..1
    property real nlR: 0
    property real lastMs: 0
    readonly property bool ticking: spinTimer.running      // for the dev harness

    readonly property bool wantSpin: active && live && power && playing && hasTrack
    readonly property real reelSpeed: 110     // deg/s at full spin, both reels
    readonly property real tapeSpeed: 380    // tape linear speed at full spin, px/s

    // wound-tape radius of each pack (px): area-linear between empty and full
    // The packs follow the ALBUM (the queue), not the track: track n of N plus
    // how far into it. Unknown queue position (a stream): the track's own progress.
    property int trackIndex: -1              // 0-based position in the queue
    property int trackTotal: 0               // tracks in the queue
    // The cover: a new one is only taken once the host's URL has stayed put for
    // 400 ms (it can flap on a track change), and it is loaded from scratch -- the
    // image is emptied first, so the PREVIOUS cover is never left showing on the
    // turning reel while the new one loads (a black plate stands in meanwhile).
    property url shownArt: ""
    property url coverSrc: ""
    // an EMPTY url (no cover, or the host blanking it between tracks) only removes
    // the cover if it stays empty for 4 s; a real one replaces it after 400 ms
    onArtworkChanged: {
        if (artwork.toString() !== "") { artClear.stop(); artDebounce.restart() }
        else artClear.restart()
    }
    Timer {
        id: artDebounce
        interval: 400
        onTriggered: {
            if (root.artwork.toString() === "" || root.artwork === root.shownArt) return
            root.shownArt = root.artwork; root.coverSrc = ""; artLoad.restart()
        }
    }
    Timer {
        id: artClear
        interval: 4000
        onTriggered: if (root.artwork.toString() === "") { root.shownArt = ""; root.coverSrc = "" }
    }
    Timer { id: artLoad; interval: 40; onTriggered: root.coverSrc = root.shownArt }
    readonly property real trackP: Math.max(0, Math.min(1, progress))
    readonly property real prog: trackTotal > 0 && trackIndex >= 0
        ? Math.max(0, Math.min(1, (trackIndex + trackP) / trackTotal)) : trackP
    readonly property real rL: 255 * Math.sqrt(0.19 + (1 - prog) * 0.81)
    readonly property real rR: 255 * Math.sqrt(0.19 + prog * 0.81)

    // tape path geometry (must match reel.py: ROLL_X / ROLL_Y / ROLL_R)
    readonly property real rollY: 792
    readonly property real rollR: 17
    readonly property var rollX: [398.5, 878.5]

    // ── levels: the kiosk only switches its Vu meter on for the built-in cassette
    // scene, so this scene turns it on itself while it is playing and reads the
    // levels (0..100, this device's own audio) straight from it. Without a host Vu
    // (dev harness) it just uses the levelL / levelR it is given.
    readonly property bool hasVuHost: typeof Vu !== "undefined"
    readonly property real vuL: hasVuHost ? Vu.left : 0
    readonly property real vuR: hasVuHost ? Vu.right : 0
    property bool vuForced: false
    function _syncVu() {
        if (!hasVuHost) return
        // computed here, not read from wantSpin: that binding updates after the
        // on...Changed handlers that call this
        if (active && live && power && playing && hasTrack) {
            vuForced = true
            if (!Vu.active) Vu.active = true
        } else if (vuForced) {
            vuForced = false
            Vu.active = false
        }
    }
    // the host's own binding may switch it off again: put it back while we play
    Connections {
        target: root.hasVuHost ? Vu : null
        ignoreUnknownSignals: true
        function onActiveChanged() { if (!Vu.active && root.active && root.live && root.power && root.playing && root.hasTrack) Vu.active = true }
    }

    // the capture harness calls this; nothing to reveal (controls are always on)
    function press(which) {}

    function tick() {
        var now = Date.now()
        var dt = lastMs > 0 ? Math.min(0.1, (now - lastMs) / 1000) : 0.033
        lastMs = now

        var tgtF = wantSpin ? 1 : 0
        spinF += (tgtF - spinF) * (1 - Math.exp(-dt / 0.6))   // ~2 s spin up/down
        var v = tapeSpeed * spinF
        // both reels turn alike, counter-clockwise: the tape leaves the supply reel on
        // its left (moving down) and comes onto the take-up reel on its right (moving up)
        angleL = (angleL - reelSpeed * spinF * dt) % 360
        angleR = angleL
        tapePos = (tapePos + v * dt) % 1000

        var tL = wantSpin ? Math.min(1, Math.max(levelL, vuL) / 100) : 0
        var tR = wantSpin ? Math.min(1, Math.max(levelR, vuR) / 100) : 0
        var k = 1 - Math.exp(-dt / 0.28)      // ~300 ms VU ballistics
        nlL += (tL - nlL) * k
        nlR += (tR - nlR) * k

        // everything has come to rest -> draw the final pose once and stop
        if (!wantSpin && spinF < 0.02 && nlL < 0.01 && nlR < 0.01) {
            spinF = 0; nlL = 0; nlR = 0; lastMs = 0
            _paintVU()
            tapeCanvas.requestPaint()
            spinTimer.stop()
            return
        }
        _paintVU()
        if (spinF > 0.02) tapeCanvas.requestPaint()
    }

    function _restate() {
        _syncVu()
        if (!live || !active) {
            spinTimer.stop()                 // final still pose, no timer
            spinF = 0; nlL = 0; nlR = 0; lastMs = 0
            _paintVU()
            tapeCanvas.requestPaint()
        } else if (!spinTimer.running) {
            lastMs = 0                       // spin up, or settle then self-stop
            spinTimer.start()
        }
    }

    function _paintVU() {
        if (vuLWrap.item) vuLWrap.item.repaint()
        if (vuRWrap.item) vuRWrap.item.repaint()
    }

    Component.onCompleted: { shownArt = artwork; coverSrc = artwork; _restate() }
    onLiveChanged: _restate()
    onActiveChanged: _restate()
    onPowerChanged: _restate()
    Component.onDestruction: if (vuForced && hasVuHost) Vu.active = false
    onPlayingChanged: _restate()
    onHasTrackChanged: _restate()
    onRLChanged: tapeCanvas.requestPaint()
    onRRChanged: tapeCanvas.requestPaint()

    Timer { id: spinTimer; interval: 33; repeat: true; running: false; onTriggered: root.tick() }

    // ── the scaled 1280x1211 stage ──────────────────────────────────────
    Item {
        id: stage
        width: root.dw; height: root.dh
        transformOrigin: Item.TopLeft
        scale: root.s
        x: (root.width - root.dw * root.s) / 2
        y: (root.height - root.dh * root.s) / 2

        // the drawn deck
        Image {
            anchors.fill: parent
            source: root.assetsBase + "deck.png"
            sourceSize: Qt.size(root.dw, root.dh)
            smooth: true
        }

        // ── the tape (UNDER the reels: hidden behind the flanges, it shows only once it leaves their rim): pack -> left roller -> under the heads -> right roller -> pack.
        // External tangents (outer side) between each pack circle and its guide roller, wrapped
        // round the underside of the roller; repainted only while something moves.
        Canvas {
            id: tapeCanvas
            x: 0; y: 0; width: root.dw; height: 840
            renderStrategy: Canvas.Cooperative
            onPaint: {
                var ctx = getContext("2d")
                ctx.reset(); ctx.clearRect(0, 0, width, height)
                var ry = root.rollY, rr = root.rollR
                var yb = ry + rr                          // the run under the rollers
                var pk = [[root.reelCx[0], root.reelCy, root.rL, root.rollX[0]],
                          [root.reelCx[1], root.reelCy, root.rR, root.rollX[1]]]
                // left: external tangent on the outer (left) side of pack and roller, n.x < 0
                function ang(c) {
                    var dx = c[3] - c[0], dy = ry - c[1]
                    var d = Math.sqrt(dx * dx + dy * dy)
                    return Math.atan2(dy, dx) + Math.acos(Math.max(-0.999, Math.min(0.999, (c[2] - rr) / d)))
                }
                var thL = ang(pk[0])
                // right side is the mirror image (x' = 1277 - x) with its own radius
                var m = pk[1]
                var mc = [1277 - m[0], m[1], m[2], 1277 - m[3]]
                var thR = ang(mc)
                var p1x = pk[0][0] + pk[0][2] * Math.cos(thL), p1y = pk[0][1] + pk[0][2] * Math.sin(thL)
                var p2x = pk[0][3] + rr * Math.cos(thL),       p2y = ry + rr * Math.sin(thL)
                var q1x = 1277 - (mc[0] + mc[2] * Math.cos(thR)), q1y = mc[1] + mc[2] * Math.sin(thR)
                var q2x = 1277 - (mc[3] + rr * Math.cos(thR)),    q2y = ry + rr * Math.sin(thR)
                function path() {
                    ctx.beginPath()
                    ctx.moveTo(p1x, p1y); ctx.lineTo(p2x, p2y)
                    ctx.arc(root.rollX[0], ry, rr, Math.atan2(p2y - ry, p2x - root.rollX[0]), Math.PI / 2, true)
                    // under the roller the tape runs on into the slot in the head
                    // housing's cover plate (x 452 / 825) and is gone: it is inside
                    ctx.lineTo(452, yb)
                    ctx.moveTo(825, yb); ctx.lineTo(root.rollX[1], yb)
                    ctx.arc(root.rollX[1], ry, rr, Math.PI / 2, Math.atan2(q2y - ry, q2x - root.rollX[1]), true)
                    ctx.lineTo(q1x, q1y)
                }
                ctx.lineCap = "butt"; ctx.lineJoin = "round"
                // Qt's reset() keeps the previous dash pattern: force "solid" first
                ctx.setLineDash([100000, 0]); ctx.lineDashOffset = 0
                ctx.translate(1.5, 2.5); path()                       // soft drop shadow
                ctx.strokeStyle = "rgba(0,0,0,0.35)"; ctx.lineWidth = 6; ctx.stroke()
                ctx.translate(-1.5, -2.5); path()                     // the tape body
                ctx.strokeStyle = "#2b2118"; ctx.lineWidth = 5.5; ctx.stroke()
                ctx.strokeStyle = "#52402e"; ctx.lineWidth = 3; ctx.stroke()
                // marks sliding along the tape at tape speed
                ctx.setLineDash([3, 71]); ctx.lineDashOffset = -root.tapePos
                ctx.strokeStyle = "rgba(235,215,170,0.75)"; ctx.lineWidth = 3; ctx.stroke()
                ctx.setLineDash([100000, 0]); ctx.lineDashOffset = 0
            }
        }

        // the head monobloc sits ABOVE the tape: the tape slips in under its black housing
        Image {
            source: root.assetsBase + "head.png"
            x: 336; y: 734; width: 604; height: 116
            smooth: true
        }

        // the two reels: wound tape (pack.png, scaled to the current radius:
        // the supply shrinks and the take-up grows with progress) under the
        // spinning flange (reel.png), the hub (hub.png) on top
        Repeater {
            model: 2
            Item {
                id: reelItem
                required property int index
                readonly property real frac: (index === 0 ? root.rL : root.rR) / 255
                readonly property real ang: index === 0 ? root.angleL : root.angleR
                x: root.reelCx[index]; y: root.reelCy
                Image {
                    readonly property real d: 2 * 255 * reelItem.frac
                    source: root.assetsBase + "pack.png"
                    width: d; height: d; x: -d / 2; y: -d / 2
                    sourceSize: Qt.size(514, 514)
                    smooth: true
                    rotation: reelItem.ang
                }
                Image {
                    source: root.assetsBase + "reel.png"
                    width: 586; height: 586; x: -293; y: -293
                    smooth: true
                    rotation: reelItem.ang
                }
                // plain MASTER label on the flange, turning with it (hidden on the
                // left reel while the album cover is shown)
                Item {
                    width: 0; height: 0
                    rotation: reelItem.ang
                    visible: !(reelItem.index === 0 && root.shownArt.toString() !== "")
                    Rectangle {
                        x: 159.5 - 62; y: 99.6 - 24; width: 124; height: 48; radius: 3
                        color: "#050506"
                        Rectangle { x: 0; y: 0; width: parent.width; height: 12; radius: 3; color: "#1a5bcc" }
                        Text {
                            anchors.centerIn: parent; anchors.verticalCenterOffset: 6
                            text: "MASTER"; color: "#f5f5f5"
                            font.pixelSize: 20; font.bold: true; font.letterSpacing: 2
                        }
                    }
                }
                // album cover on the LEFT reel: a sticker in the gap between two windows,
                // lined up with the gap and turning with the flange
                Item {
                    width: 0; height: 0
                    rotation: reelItem.ang
                    visible: reelItem.index === 0 && root.shownArt.toString() !== ""
                    Rectangle {
                        x: 188 * Math.cos(5 * Math.PI / 6) - 60; y: 188 * Math.sin(5 * Math.PI / 6) - 60
                        width: 120; height: 120; radius: 3
                        rotation: -30; transformOrigin: Item.Center
                        color: "#050506"
                        Image {
                            anchors.fill: parent; anchors.margins: 3
                            source: reelItem.index === 0 ? root.coverSrc : ""
                            cache: false
                            opacity: status === Image.Ready ? 1 : 0
                            fillMode: Image.PreserveAspectCrop
                            sourceSize: Qt.size(240, 240)
                            asynchronous: true; smooth: true
                        }
                    }
                }
                Image {
                    source: root.assetsBase + "reel-light.png"      // static light: does not turn
                    width: 586; height: 586; x: -293; y: -293
                    smooth: true
                }
                Image {
                    source: root.assetsBase + "hub.png"
                    width: 204; height: 204; x: -102; y: -102
                    smooth: true
                    rotation: reelItem.ang
                }
            }
        }

        // ── VU needles: only the live needle is drawn here (the scale/numbers/
        // "VU"/red zone are baked into deck.png over the real cream). Each needle
        // pivots far below its face at (pivotX, 1415) -- matching reel.py's
        // VU_CX / VU_PIVOT_Y -- so the sweep is long and shallow, and is clipped
        // to the face box so it emerges from the bottom notch like the real one.
        Component {
            id: vuNeedle
            Item {
                property real level: 0
                property real pivotX: 0                     // face-local pivot x
                clip: true
                readonly property real pivotY: 1415 - 1021   // face-local pivot y
                readonly property real rad: 372             // tip radius (196 x 1.9)
                readonly property real aMin: -17 * Math.PI / 180
                readonly property real aMax: 15.2 * Math.PI / 180
                function repaint() { cv.requestPaint() }
                Canvas {
                    id: cv
                    anchors.fill: parent
                    renderStrategy: Canvas.Cooperative
                    onPaint: {
                        var ctx = getContext("2d")
                        ctx.reset(); ctx.clearRect(0, 0, width, height)
                        var a = -Math.PI / 2 + parent.aMin
                                + (parent.aMax - parent.aMin) * Math.max(0, Math.min(1, parent.level))
                        var tx = parent.pivotX + Math.cos(a) * parent.rad
                        var ty = parent.pivotY + Math.sin(a) * parent.rad
                        ctx.strokeStyle = "#2a241f"; ctx.lineWidth = 2.6; ctx.lineCap = "round"
                        ctx.beginPath(); ctx.moveTo(parent.pivotX, parent.pivotY)
                        ctx.lineTo(tx, ty); ctx.stroke()
                    }
                }
            }
        }
        Loader { id: vuLWrap; x: 90; y: 1021; width: 230; height: 134
                 sourceComponent: vuNeedle
                 onLoaded: { item.pivotX = 205 - 90
                             item.level = Qt.binding(function () { return root.nlL }) } }
        Loader { id: vuRWrap; x: 338; y: 1021; width: 230; height: 134
                 sourceComponent: vuNeedle
                 onLoaded: { item.pivotX = 453 - 338
                             item.level = Qt.binding(function () { return root.nlR }) } }

        // the tape counter: live MIN:SEC from elapsed, over the blanked window
        Item {
            x: 603; y: 607; width: 73; height: 36
            Text {
                anchors.centerIn: parent
                color: root.power ? "#e4ddc8" : "#3a3a3a"
                font.family: "monospace"; font.pixelSize: 24; font.bold: true
                text: {
                    var e = Math.max(0, Math.floor(root.elapsed))
                    var m = Math.floor(e / 60), sec = e % 60
                    return (m < 10 ? "0" : "") + m + ":" + (sec < 10 ? "0" : "") + sec
                }
            }
        }

        // ── live touch controls over the real buttons ───────────────────
        Repeater {
            model: [
                { name: "prev", bx: 401, by: 858, bw: 84, bh: 72 },
                { name: "play", bx: 509, by: 858, bw: 84, bh: 72 },
                { name: "pause", bx: 617, by: 858, bw: 84, bh: 72 },
                { name: "stop", bx: 725, by: 858, bw: 84, bh: 72 },
                { name: "next", bx: 833, by: 858, bw: 84, bh: 72 },
                { name: "power", bx: 70,  by: 858, bw: 84, bh: 72 }
            ]
            MouseArea {
                required property var modelData
                // hit zone 10 px larger than the drawn key on every side
                x: modelData.bx - 10; y: modelData.by - 10
                width: modelData.bw + 20; height: modelData.bh + 20
                cursorShape: Qt.PointingHandCursor
                onClicked: root.action(modelData.name, undefined)
                Rectangle {
                    anchors.fill: parent; anchors.margins: 10; radius: 6; color: "#ffffff"
                    opacity: parent.pressed ? 0.22 : 0
                    Behavior on opacity { NumberAnimation { duration: 90 } }
                }
            }
        }

        // ── volume on the OUTPUT knob ───────────────────────────────────
        Item {
            id: vol
            x: 1144; y: 870; width: 48; height: 48
            visible: !root.volumeFixed
            readonly property real kx: width / 2
            readonly property real ky: height / 2
            // 0 -> lower-left, 100 -> lower-right, sweeping over the top
            readonly property real ang: (-130 + 260 * Math.max(0, Math.min(100, root.volume)) / 100) * Math.PI / 180
            Rectangle {
                width: 7; height: 7; radius: 3.5
                color: "#f2efe6"; border.color: "#20242c"; border.width: 1
                x: vol.kx + Math.sin(vol.ang) * 17 - width / 2
                y: vol.ky - Math.cos(vol.ang) * 17 - height / 2
            }
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.SizeVerCursor
                property real startY: 0
                property real startV: 0
                onPressed: (m) => { startY = m.y; startV = root.volume }
                onPositionChanged: (m) => {
                    var v = Math.round(Math.max(0, Math.min(100, startV + (startY - m.y) * 0.7)))
                    root.action("volume", { level: v })
                }
            }
        }

        // ── power-off veil ──────────────────────────────────────────────
        Rectangle {
            anchors.fill: parent
            color: "#05070c"
            opacity: root.power ? 0 : 0.5
            visible: opacity > 0
            Behavior on opacity { NumberAnimation { duration: 220 } }
        }
    }
}
