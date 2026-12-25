// Nixie-tube clock: an alternative look for the full-screen clock (the
// screensaver), chosen in Settings → Clock. NOT a Now Playing animation —
// it is hosted by Screensaver.qml in place of the classic digits and never
// appears in the animations list or the store. Shows the time with the music
// paused or stopped, just like the classic clock. A tap shows the date (day,
// month, year) for 5 seconds. One Timer a second, only while visible.
//
// It takes the same inputs every built-in scene gets (assetsBase, devScale,
// live, active); it uses only assetsBase/devScale/live/active and reads the
// system clock for the time. Pure QtQuick, its PNGs in assets/clock/nixie/.
import QtQuick

Item {
    id: root
    // inputs the host provides, as to every scene
    property url assetsBase
    property real devScale: 1
    property bool live: true
    property bool active: false
    property bool playing: false
    property bool hasTrack: false
    property real progress: 0
    property string artwork: ""
    property string mediaKey: ""
    property string title: ""
    property string subtitle: ""

    property string digitos: "102847"        // pose of the still thumbnails
    property bool verData: false
    property bool ponto: true

    function dois(n) { return n < 10 ? "0" + n : "" + n }
    function atualizar() {
        var d = new Date()
        digitos = verData ? dois(d.getDate()) + dois(d.getMonth() + 1) + dois(d.getFullYear() % 100)
                       : dois(d.getHours()) + dois(d.getMinutes()) + dois(d.getSeconds())
        ponto = verData || d.getSeconds() % 2 === 0
        // aim the next tick just after the turn of the second
        relogio.interval = 1015 - d.getMilliseconds()
        relogio.restart()
    }
    function ligar() { if (live && active) atualizar(); else relogio.stop() }
    onActiveChanged: ligar()
    Component.onCompleted: ligar()
    Timer { id: relogio; onTriggered: root.atualizar() }
    Timer { id: volta; interval: 5000; onTriggered: { root.verData = false; if (root.active) root.atualizar() } }

    // drawn on a 1200 x 600 canvas, centred and kept in proportion
    readonly property real s: Math.min(width / 1200, height / 600)
    readonly property real x0: (width - 1200 * s) / 2
    readonly property real y0: (height - 600 * s) / 2

    component Figura: Image {
        property string arquivo: ""
        // Wait for the host to set assetsBase: the screensaver's Loader is
        // asynchronous, so the images are evaluated once with an empty base
        // (a failed "tubo.png" load) before onLoaded assigns it. Guard it so
        // they only resolve once the real base is in, no stray load errors.
        source: (arquivo !== "" && String(root.assetsBase) !== "") ? root.assetsBase + arquivo : ""
        smooth: true
        sourceSize.width: Math.max(1, Math.round(width * root.devScale))
        sourceSize.height: Math.max(1, Math.round(height * root.devScale))
    }

    Rectangle {
        anchors.fill: parent; radius: 20 * root.s
        border.width: Math.max(1, 1.5 * root.s); border.color: "#4a3020"
        gradient: Gradient {
            GradientStop { position: 0; color: "#120c0a" }
            GradientStop { position: 0.72; color: "#1c110b" }
            GradientStop { position: 1; color: "#080504" }
        }
    }
    Figura { arquivo: "base.png"; x: root.x0; y: root.y0; width: 1200 * root.s; height: 600 * root.s }

    Repeater {
        model: 6
        Item {
            id: tubo
            required property int index
            readonly property string d: root.digitos.charAt(index)
            property string aceso: ""
            property string apagando: ""
            x: root.x0 + (38 + index * 176 + Math.floor(index / 2) * 34) * root.s
            y: root.y0 + 62 * root.s
            width: 176 * root.s; height: 440 * root.s
            onDChanged: trocar()
            Component.onCompleted: { aceso = d }
            function trocar() {
                if (aceso === d) return
                apagando = aceso; aceso = d
                if (root.live) fusao.restart()
            }
            Figura { arquivo: "tubo.png"; anchors.fill: parent }
            Figura { id: velho; arquivo: tubo.apagando !== "" ? "d" + tubo.apagando + ".png" : ""; anchors.fill: parent; opacity: 0; visible: opacity > 0 }
            Figura { id: novo; arquivo: tubo.aceso !== "" ? "d" + tubo.aceso + ".png" : ""; anchors.fill: parent }
            Figura { arquivo: "vidro.png"; anchors.fill: parent }
            ParallelAnimation {
                id: fusao
                NumberAnimation { target: velho; property: "opacity"; from: 0.9; to: 0; duration: 220 }
                NumberAnimation { target: novo; property: "opacity"; from: 0.15; to: 1; duration: 160 }
            }
        }
    }
    Repeater {          // the colons between the pairs
        model: 2
        Figura {
            required property int index
            arquivo: "pontos.png"
            width: 60 * root.s; height: 440 * root.s
            x: root.x0 + (377 + index * 386) * root.s; y: root.y0 + 62 * root.s
            opacity: root.ponto ? 1 : 0.22
        }
    }
    MouseArea {
        anchors.fill: parent; enabled: root.live
        onClicked: {
            root.verData = !root.verData
            if (root.verData) volta.restart(); else volta.stop()
            root.atualizar()
        }
    }
}
