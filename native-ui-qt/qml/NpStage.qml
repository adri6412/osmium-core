// Now Playing at full screen, opened by the button next to the clock: with
// the VU meters on, the two meters large and centred with only the track's
// title, artist and progress below; with the VU meters off and an animation
// chosen, that animation over the whole screen: the same scene as in the
// panel, only larger; with the lyrics in the panel, the lyrics alone, large
// and centred, following the playback like a karaoke screen.
//
// It lives inside NowPlaying (it slides with it) and covers it; while it is
// open NowPlaying hides its own meters and animation, so only one of each
// ever runs. Like NowPlaying, everything that does not move sits in a layer
// baked once: a frame is one quad plus the needles or the scene.
import QtQuick
import Hifi
import Hifi.Ui

Item {
    id: root
    property string mode: ""                     // "" closed, "vu", "anim", "lyrics"
    property string animKind: Player.npAnimation // the scene, for "anim"
    property real devScale: 1
    property bool shown: false                   // on screen (NowPlaying shown and this open)
    signal close()
    visible: mode !== ""

    // swallow every touch that is not on a control: nothing below reacts
    MouseArea { anchors.fill: parent }

    function fmt(t) {
        t = Math.max(0, Math.floor(t || 0))
        var h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60
        return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (s < 10 ? "0" : "") + s
    }
    readonly property string sub: [Player.artist, Player.album].filter(function(x) { return !!x }).join(" · ")

    Item {
        id: still
        anchors.fill: parent
        layer.enabled: root.shown
        layer.textureSize: Qt.size(Math.round(width * root.devScale), Math.round(height * root.devScale))
        layer.format: ShaderEffectSource.RGB
        Rectangle {
            anchors.fill: parent
            gradient: Gradient {
                GradientStop { position: 0.0; color: "#101010" }
                GradientStop { position: 0.6; color: "#070707" }
                GradientStop { position: 1.0; color: "#000000" }
            }
        }
        // track information: large under the meters, one line under a scene
        Text {
            visible: root.mode === "vu"
            x: 80; width: parent.width - 160; y: parent.height - 122; height: 34
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            text: Player.title; elide: Text.ElideRight
            color: Theme.white; font.family: Theme.font; font.pixelSize: 26; font.bold: true
        }
        Text {
            visible: root.mode === "vu"
            x: 80; width: parent.width - 160; y: parent.height - 86; height: 24
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            text: root.sub; elide: Text.ElideRight
            color: Theme.gold; font.family: Theme.font; font.pixelSize: 17
        }
        Text {
            visible: root.mode === "anim" || root.mode === "lyrics"
            // above the progress bar under the lyrics, at the bottom under a scene
            x: 80; width: parent.width - 160; y: parent.height - (root.mode === "lyrics" ? 80 : 44); height: 24
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            // a radio: its station too (Player.stationName is only set for streams)
            text: {
                var l = [Player.title !== Player.stationName ? Player.title : "", Player.artist,
                         Player.album === "" ? Player.stationName : ""]
                return l.filter(function(x, i) { return !!x && l.indexOf(x) === i }).join(" · ")
            }
            elide: Text.ElideRight
            color: Theme.silverA(0.75); font.family: Theme.font; font.pixelSize: 15
        }
    }

    // ── the VU meters ──────────────────────────────────────────────────────
    VuPanel {
        x: 40; y: 58; width: parent.width - 80; height: parent.height - 192
        visible: root.mode === "vu"; devScale: root.devScale
    }
    // ── the lyrics ─────────────────────────────────────────────────────────
    Lyrics {
        x: 48; y: 54; width: parent.width - 96; height: parent.height - 142
        visible: root.mode === "lyrics"; active: root.shown && root.mode === "lyrics"
        color: "transparent"
        fontSize: 30; centered: true; grow: 1.14; leading: 1.5
    }
    // progress: outside the layer, it changes twice a second
    Item {
        visible: root.mode === "vu" || root.mode === "lyrics"
        x: 112; y: parent.height - 48; width: parent.width - 224; height: 24
        Text { x: -80; width: 68; height: parent.height; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
               text: root.fmt(Player.elapsed); color: Theme.silverA(0.7); font.family: Theme.mono; font.pixelSize: 13 }
        Text { x: parent.width + 12; width: 68; height: parent.height; verticalAlignment: Text.AlignVCenter
               text: root.fmt(Player.duration); color: Theme.silverA(0.7); font.family: Theme.mono; font.pixelSize: 13 }
        Rectangle {
            id: bar
            y: 9; width: parent.width; height: 6; radius: 3; color: Theme.wa(0.10)
            Rectangle {
                height: parent.height; radius: 3; color: Theme.gold
                width: Player.duration > 0 ? parent.width * Math.max(0, Math.min(1, Player.elapsed / Player.duration)) : 0
            }
        }
        MouseArea {
            anchors.fill: parent; anchors.topMargin: -10; anchors.bottomMargin: -10
            enabled: Player.duration > 0
            onClicked: (m) => Player.seekFraction(m.x / width)
        }
    }

    // ── the animation ──────────────────────────────────────────────────────
    // as large as the screen allows: from under the close button to just
    // above the track line
    NpAnimation {
        id: stageAnim
        x: 12; y: 54; width: parent.width - 24; height: parent.height - 102
        kind: root.mode === "anim" ? root.animKind : ""
        active: root.shown && root.mode === "anim"
        devScale: root.devScale
    }
    // true while a scene that reads the VU daemon (meters / spectrum) is staged,
    // so NowPlaying keeps Vu.active on for it
    readonly property bool wantsVu: root.mode === "anim" && stageAnim.wantsVu

    RoundButton { x: 20; y: 12; width: 38; height: 38; icon: "minimize-2"; iconSize: 20; onClicked: root.close() }
}
