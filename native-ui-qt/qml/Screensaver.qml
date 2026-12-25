// L'orologio a schermo intero (Screensaver.jsx / screensaver.c): dopo un
// minuto senza tocchi e senza musica, oppure alzato a mano dall'orologio del
// Now Playing (allora si toglie solo con un tocco). Dissolvenza di 1 s, sfondo
// che si sposta fra 5 posizioni ogni 45 s, due punti che lampeggiano.
import QtQuick
import QtQuick.Shapes
import Hifi.Ui

Item {
    id: root
    property int idleMs: 60000
    property real lastInput: 0
    property bool blocked: false
    property bool active: false
    property bool manual: false
    property bool closing: false
    property real shownAt: 0
    property real devScale: 1
    visible: active
    anchors.fill: parent

    // The look of the clock: "classic" (the digits below) or "nixie" (the
    // Nixie-tube clock, ClockNixie.qml). Chosen in Settings → Clock, persisted
    // in /etc/hifi-player/clock-style (api_server /clock_style); re-read each
    // time the clock comes up, so a change takes effect the next time it shows.
    property string clockStyle: "classic"
    function refreshClockStyle() { clockStyle = Sys.conf("clock-style", "classic") }
    Component.onCompleted: refreshClockStyle()

    property real fade: 0
    Behavior on fade { NumberAnimation { duration: Theme.dur(1000); easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeInOut } }
    // 🚨 Quando il fondo nero e' del tutto opaco, sotto non si vede piu' niente:
    // App.qml nasconde le schermate, e con loro si spengono i VU (Vu.active
    // segue `shown` di NowPlaying). Senza questo, con lo schermo coperto e la
    // musica in riproduzione — il salvaschermo alzato a mano resta su —
    // l'interfaccia continuava a ridisegnare gli aghi a piena velocita', con il
    // consumo di quando e' in primo piano. Durante la dissolvenza (in entrata
    // fino a 1, e per tutta l'uscita) resta invece tutto visibile, o si
    // vedrebbe il nero al posto dell'app.
    readonly property bool covering: active && !closing && fade >= 0.999
    function show(man) {
        if (active && !closing) return
        refreshClockStyle()
        active = true; closing = false; manual = !!man
        shownAt = Sys.now(); driftIdx = 0; dx = 0; dy = 0
        fade = 1
    }
    function hide() { if (!active || closing) return; closing = true; fade = 0 }
    Timer { interval: 50; repeat: true; running: root.closing; onTriggered: if (root.fade === 0) { root.active = false; root.closing = false; root.manual = false; Sys.reapplyPointer() } }
    // Il minuto si conta dal piu' recente fra l'ultimo tocco e la fine della
    // musica: contato solo dal tocco, chi ascoltava senza toccare trovava
    // l'orologio appena messo in pausa (e durante il cambio disco del
    // caricatore, che ferma la musica per qualche secondo).
    property real silentSince: Sys.now()
    readonly property bool playingNow: Player.playing
    onPlayingNowChanged: if (!playingNow) silentSince = Sys.now()
    // Uno stream remoto acceso e caricato (radio / servizio) conta come
    // "in riproduzione" per l'orologio automatico, anche quando `Player.playing`
    // cade per qualche decina di secondi: una radio che ribuffera o uno status
    // poll andato stantio (player.cpp) azzerano `playing` pur con lo stream vivo,
    // e col minuto di inattivita' (idleMs 60 s) l'orologio saliva sopra la radio
    // (#139B). `remote`/`url`/`power` vengono da metaChanged, indipendenti dal
    // flag playing. L'orologio alzato a mano non e' toccato.
    //
    // Ma `remote`/`url`/`power` restano impostati anche DOPO aver fermato la
    // radio (non arriva un metaChanged che li azzeri), quindi da soli lasciavano
    // `liveStream` vero per sempre: una volta ascoltata una radio, l'orologio
    // automatico non saliva mai piu' finche' la sorgente remota non veniva
    // cambiata (#162). La finestra di grazia che lo delimita NON sta qui: un
    // binding che leggesse Sys.now() non si rivaluterebbe allo scorrere del
    // tempo (il tempo non e' una property reattiva), resterebbe al valore in
    // cache. Sta nel Timer sotto, che Sys.now() lo rilegge fresco a ogni tick:
    // `liveStream` e' solo "sorgente remota presente", la grazia la applica lui.
    property int liveGraceMs: 120000
    readonly property bool liveStream: Player.power && Player.remote && Player.url !== ""
    // un minuto di inattivita' senza riproduzione locale; se la musica riparte
    // da fuori si toglie da solo (tranne quello alzato a mano)
    Timer {
        interval: 5000; repeat: true; running: true
        onTriggered: {
            // sorgente remota viva = presente E (suona ora, o ha smesso da meno
            // di liveGraceMs): Sys.now() riletto qui a ogni tick, non in un
            // binding (#162). Copre il ribuffer di #139B, scade quando e' ferma.
            var live = root.liveStream && (Player.playing || Sys.now() - root.silentSince < root.liveGraceMs)
            if (!root.active) {
                if (!Player.playing && !live && Sys.now() - Math.max(root.lastInput, root.silentSince) >= root.idleMs && !root.blocked) root.show(false)
            } else if (!root.manual && (Player.playing || live)) root.hide()
        }
    }
    // sfondo che si sposta: gli stessi 5 sfasamenti del JSX
    readonly property var drift: [[0, 0], [0.08, 0.05], [-0.06, 0.09], [0.05, -0.07], [-0.08, -0.04]]
    property int driftIdx: 0
    property real dx: 0
    property real dy: 0
    Behavior on dx { NumberAnimation { duration: Theme.dur(4000); easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeInOut } }
    Behavior on dy { NumberAnimation { duration: Theme.dur(4000); easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeInOut } }
    Timer { interval: 45000; repeat: true; running: root.active; onTriggered: { root.driftIdx = (root.driftIdx + 1) % 5; root.dx = root.drift[root.driftIdx][0]; root.dy = root.drift[root.driftIdx][1] } }
    property date now: new Date()
    Timer { interval: 500; repeat: true; running: root.active; triggeredOnStart: true; onTriggered: root.now = new Date() }

    Rectangle { anchors.fill: parent; color: Qt.rgba(0, 0, 0, root.fade) }
    // bg-gradient-to-br su un elemento inset:-50% (largo il doppio della tela): la
    // deriva x:'8%' e' relativa a QUELLO, quindi vale il 16 % della tela
    Item {
        id: driftBg
        x: -parent.width / 2 + root.dx * parent.width * 2; y: -parent.height / 2 + root.dy * parent.height * 2
        width: parent.width * 2; height: parent.height * 2
        opacity: 0.2 * root.fade
        Shape {
            anchors.fill: parent
            ShapePath {
                strokeWidth: -1
                fillGradient: LinearGradient {
                    x1: 0; y1: 0; x2: driftBg.width; y2: driftBg.height
                    GradientStop { position: 0; color: Theme.dark }
                    GradientStop { position: 0.5; color: Theme.black }
                    GradientStop { position: 1; color: Theme.gray }
                }
                startX: 0; startY: 0
                PathLine { x: driftBg.width; y: 0 }
                PathLine { x: driftBg.width; y: driftBg.height }
                PathLine { x: 0; y: driftBg.height }
                PathLine { x: 0; y: 0 }
            }
        }
    }
    // the Nixie-tube clock, when chosen: hosted here like a scene, the same
    // inputs a built-in animation gets. Its own date-tap stays covered by the
    // dismiss MouseArea below, so a touch wakes the screen as with the classic
    // clock. The classic digits are hidden while this is up.
    Loader {
        anchors.fill: parent
        opacity: root.fade
        // only while the clock is on screen (or fading), so its images are not
        // kept decoded in the background; loaded off the main thread so raising
        // the clock never hitches
        asynchronous: true
        active: root.clockStyle === "nixie" && (root.active || root.fade > 0)
        source: active ? Qt.resolvedUrl("ClockNixie.qml") : ""
        onLoaded: {
            item.assetsBase = "file://" + Sys.assets + "/clock/nixie/"
            item.devScale = Qt.binding(function() { return root.devScale })
            item.live = Qt.binding(function() { return !root.closing })
            item.active = Qt.binding(function() { return root.active })
        }
    }
    Item {
        anchors.fill: parent
        visible: root.clockStyle !== "nixie"
        opacity: root.fade
        readonly property real cy: height / 2 - 40
        Row {
            id: clock
            anchors.horizontalCenter: parent.horizontalCenter
            y: parent.cy + 64 - 192 * 0.78
            spacing: 16
            // 🚨 renderType a curve: a 192 px i campi di distanza (il modo predefinito
            // di Qt) sono generati da un atlante a misura limitata e poi ingranditi,
            // e i bordi delle cifre vengono morbidi. Le curve sono indipendenti dalla
            // risoluzione, come il testo di Chromium.
            Text { text: Qt.formatTime(root.now, "HH"); color: Theme.white; font.family: Theme.font; font.pixelSize: 192; font.letterSpacing: 2; renderType: Text.CurveRendering }
            Text { text: ":"; color: Qt.rgba(1, 1, 1, root.now.getSeconds() % 2 === 0 ? 0.5 : 0.2); font.family: Theme.font; font.pixelSize: 160; anchors.baseline: clock.children[0].baseline; anchors.baselineOffset: -32; renderType: Text.CurveRendering }
            Text { text: Qt.formatTime(root.now, "mm"); color: Theme.white; font.family: Theme.font; font.pixelSize: 192; font.letterSpacing: 2; renderType: Text.CurveRendering }
        }
        Text { anchors.horizontalCenter: parent.horizontalCenter; y: parent.cy + 64 + 32; height: 36; verticalAlignment: Text.AlignVCenter; text: Qt.formatTime(root.now, "ss"); color: Theme.goldA(0.8); font.family: Theme.mono; font.pixelSize: 30; font.letterSpacing: 6 }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter; y: parent.cy + 64 + 32 + 36 + 16; height: 32; verticalAlignment: Text.AlignVCenter
            text: (I18n.lang === "it" ? root.now.toLocaleDateString(Qt.locale("it_IT"), "dddd d MMMM yyyy") : root.now.toLocaleDateString(Qt.locale("en_US"), "dddd, MMMM d, yyyy")).toUpperCase()
            color: Theme.silverA(0.6); font.family: Theme.font; font.pixelSize: 24; font.letterSpacing: 2.4
        }
        // the mark, faint, under the date
        BrandMark { anchors.horizontalCenter: parent.horizontalCenter; y: parent.cy + 256 - 8; cap: 11; opacity: 0.25 }
    }
    // il tocco sveglia sempre; il movimento del mouse solo se non e' voluto
    MouseArea {
        cursorShape: Qt.BlankCursor                        // cursor-none
        anchors.fill: parent
        hoverEnabled: !root.manual
        onReleased: if (Sys.now() - root.shownAt > 400) root.hide()
        onPositionChanged: if (!root.manual && Sys.now() - root.shownAt > 400) root.hide()
        onWheel: if (!root.manual) root.hide()
    }
    Keys.onPressed: if (!root.manual) root.hide()
}
