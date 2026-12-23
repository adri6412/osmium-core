// I testi del brano (plugin MusicArtistInfo), nel riquadro dei VU quando la
// vista e' "testi": fondo nero/20 r12, testo 14 px interlinea 1,625.
// Se il testo arriva con i tempi LRC ([mm:ss.xx] a inizio riga) segue la
// riproduzione riga per riga, come un karaoke: la riga in corso si accende e
// resta al centro. Mentre suona il testo non si tocca (ne' scorrere ne' saltare:
// un dito sul testo spostava la riproduzione o lasciava la vista ferma); in
// pausa si scorre e un tocco su una riga porta li' la riproduzione. Senza tempi
// resta il testo fermo da scorrere a mano.
// A schermo intero (NpStage) e' lo stesso componente, grande e centrato:
// fontSize, centered, grow e leading lo regolano da fuori.
import QtQuick
import Hifi.Ui

Rectangle {
    id: root
    property bool active: false
    property int state_: 0            // 0 non chiesti, 1 in corso, 2 trovati, 3 assenti
    property string key: ""
    property string text: ""
    property int fontSize: 14
    property bool centered: false     // righe centrate (schermo intero)
    property real grow: 1.06          // quanto cresce la riga in corso
    property real leading: 1.625
    property bool synced: false       // il testo ha i tempi
    property var lines: []            // [{ t: secondi, text }] in ordine di tempo
    property int cur: -1              // riga in corso (-1 prima della prima)
    // Player.elapsed avanza a scatti di mezzo secondo: tra uno scatto e l'altro
    // la posizione si stima dall'orologio, partendo dall'ultimo valore ricevuto
    property double anchorPos: 0
    property double anchorAt: 0
    radius: 12
    color: Theme.blackA(0.2)

    // LRC -> righe con il tempo. Una riga puo' avere piu' tempi (ritornelli):
    // diventa una voce per ciascuno. Vale come sincronizzato solo se le righe
    // col tempo sono almeno due e piu' di quelle senza.
    function parseLrc(text) {
        var lineRe = /^\s*((?:\[\d+:\d+(?:[.:]\d+)?\]\s*)+)(.*)$/
        var raw = String(text || "").split("\n"), timed = [], plain = [], untimed = 0
        for (var i = 0; i < raw.length; i++) {
            var s = raw[i].replace(/<\d+:\d+(?:\.\d+)?>/g, "")
            var m = lineRe.exec(s)
            if (!m) { plain.push(s); if (s.trim()) untimed++; continue }
            var body = m[2].trim()
            plain.push(body)
            var tsRe = /\[(\d+):(\d+)(?:[.:](\d+))?\]/g, t
            while ((t = tsRe.exec(m[1])) !== null)
                timed.push({ t: Number(t[1]) * 60 + Number(t[2]) + (t[3] ? Number("0." + t[3]) : 0), text: body, n: timed.length })
        }
        timed.sort(function(a, b) { return a.t - b.t || a.n - b.n })
        var out = []
        for (var j = 0; j < timed.length; j++) {
            var gap = timed[j].text === ""                       // stacco strumentale
            if (gap && (out.length === 0 || out[out.length - 1].text === "♪")) continue
            out.push({ t: timed[j].t, text: gap ? "♪" : timed[j].text })
        }
        return { synced: out.length >= 2 && timed.length > untimed, lines: out, plain: plain.join("\n").trim() }
    }
    // l'ultima riga con t <= pos
    function indexAt(lines, pos) {
        var lo = 0, hi = lines.length - 1, r = -1
        while (lo <= hi) {
            var mid = (lo + hi) >> 1
            if (lines[mid].t <= pos) { r = mid; lo = mid + 1 } else hi = mid - 1
        }
        return r
    }

    function position() {
        return Player.playing ? anchorPos + Math.min(1.5, (Date.now() - anchorAt) / 1000) : anchorPos
    }
    function reanchor() { anchorPos = Player.elapsed; anchorAt = Date.now(); tick() }
    function tick() {
        if (!synced) return
        var i = indexAt(lines, position() + 0.15)                // un filo in anticipo: si legge prima di cantare
        if (i !== cur) cur = i
        if (list.currentIndex !== cur) list.currentIndex = cur
    }

    function request() {
        var k = Player.trackId + "|" + Player.artist + "|" + Player.title
        if (k === key && state_ !== 0) return
        key = k
        flick.contentY = 0
        synced = false; lines = []; cur = -1
        if (!Player.trackId && !(Player.artist && Player.title)) { state_ = 3; text = ""; return }
        state_ = 1
        var mine = k
        Player.lyrics(function(t) {
            if (mine !== root.key) return
            var p = root.parseLrc(t)
            root.text = p.plain
            root.lines = p.synced ? p.lines : []
            root.synced = p.synced
            root.state_ = (p.synced || p.plain) ? 2 : 3
            if (p.synced) root.reanchor()
        })
    }
    onActiveChanged: if (active) { request(); reanchor(); recenter() }
    // riporta al centro la riga in corso (dopo uno scorrimento fatto in pausa)
    function recenter() { if (synced && cur >= 0) list.positionViewAtIndex(cur, ListView.Center) }
    property bool wasPlaying: Player.playing
    Connections {
        target: Player
        function onTrackChanged() { if (root.active) { root.state_ = 0; root.request() } }
        function onProgressChanged() { if (root.active && root.synced) root.reanchor() }
        function onControlsChanged() {
            var resumed = Player.playing && !root.wasPlaying
            root.wasPlaying = Player.playing
            if (!root.active || !root.synced) return
            root.reanchor()
            if (resumed) root.recenter()
        }
    }
    Timer {
        interval: 100; repeat: true
        running: root.active && root.synced && root.state_ === 2 && Player.playing
        onTriggered: root.tick()
    }

    // testo senza tempi: fermo, da scorrere a mano
    Flickable {
        id: flick
        anchors.fill: parent; anchors.margins: 12; anchors.leftMargin: 16; anchors.rightMargin: 16
        contentHeight: body.height
        clip: true
        visible: root.state_ === 2 && !root.synced
        flickDeceleration: 1500; maximumFlickVelocity: 4000
        Text {
            id: body
            width: flick.width
            text: root.text
            color: Theme.wa(0.9); font.family: Theme.font; font.pixelSize: root.fontSize
            lineHeight: root.leading
            horizontalAlignment: root.centered ? Text.AlignHCenter : Text.AlignLeft
            wrapMode: Text.Wrap
        }
    }
    // testo con i tempi: la riga in corso accesa e tenuta al centro
    ListView {
        id: list
        anchors.fill: parent; anchors.margins: 12; anchors.leftMargin: 16; anchors.rightMargin: 16
        clip: true
        visible: root.state_ === 2 && root.synced
        model: root.lines
        currentIndex: -1
        highlightFollowsCurrentItem: true
        highlightRangeMode: ListView.ApplyRange
        preferredHighlightBegin: height * 0.4; preferredHighlightEnd: height * 0.6
        highlightMoveDuration: 350; highlightMoveVelocity: -1
        flickDeceleration: 1500; maximumFlickVelocity: 4000
        interactive: !Player.playing
        // la riga sta in un contenitore largo quanto la lista: la ListView
        // mette lei la x dei delegati, e il testo centrato non lo sarebbe
        delegate: Item {
            id: row
            required property int index
            required property var modelData
            readonly property bool now: index === root.cur
            width: list.width; height: line.height
            Text {
                id: line
                width: row.width / root.grow                     // la riga in corso cresce senza uscire dai bordi
                x: root.centered ? (row.width - width) / 2 : 0
                horizontalAlignment: root.centered ? Text.AlignHCenter : Text.AlignLeft
                text: row.modelData.text
                color: row.now ? Theme.wa(1) : Theme.wa(row.index < root.cur ? 0.35 : 0.55)
                font.family: Theme.font; font.pixelSize: root.fontSize
                font.weight: row.now ? Font.DemiBold : Font.Normal
                lineHeight: root.leading
                wrapMode: Text.Wrap
                transformOrigin: root.centered ? Item.Center : Item.Left
                scale: row.now ? root.grow : 1
                Behavior on color { ColorAnimation { duration: 250 } }
                Behavior on scale { NumberAnimation { duration: 250; easing.type: Easing.OutCubic } }
            }
            TapHandler {
                enabled: !Player.playing
                onTapped: Player.seek(row.modelData.t)
            }
        }
    }
    Text {
        anchors.horizontalCenter: parent.horizontalCenter; y: root.centered ? (root.height - height) / 2 : 16
        visible: root.state_ !== 2
        text: root.state_ === 1 ? Tr.t("common.loading") : Tr.t("player.lyricsNone")
        color: Theme.silverA(0.5); font.family: Theme.font; font.pixelSize: root.centered ? Math.round(root.fontSize * 0.7) : 14
    }
}
