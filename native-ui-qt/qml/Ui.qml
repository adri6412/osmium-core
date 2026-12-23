// Punti d'aggancio globali fra i componenti: la tastiera a schermo e la
// radice dell'app, impostati da App.qml al completamento.
pragma Singleton
import QtQuick

QtObject {
    property var app: null
    property var vk: null
    property var dialogs: null
    property var toast: null
    property var settings: null
    property var cdrip: null
    property var folderChooser: null     // FolderChooser.qml: the one folder picker of the kiosk
    property var sources: null         // SourcesPage.qml: Music sources, its places and data
    property var addMusic: null        // AddMusicWizard.qml
    property var importMusic: null     // ImportWizard.qml: a USB stick, listen or copy
    property var overlays: null     // coda, salva playlist, sonno, finestra "nome"

    // "Avvia una radio da qui": a partire da un brano / artista / album, chiede
    // ad api_server di costruire ~40 brani affini (peso ai servizi di streaming)
    // e di accodarli IN FONDO alla coda. Il lavoro è in background: mostriamo un
    // toast di avvio e seguiamo /radio/status per quello finale.
    property Timer radioPoll: Timer {
        property int tries: 0
        interval: 1500; repeat: true
        onTriggered: {
            if (++tries > 30) { stop(); return }      // ~45 s di cortesia, poi mollo
            Api.get(Api.apiBase + "/radio/status", function(ok, d) {
                if (!ok || !d) return
                if (!d.building) {
                    stop()
                    if (toast) {
                        if (d.error) toast.say("alert-circle", Tr.t("player.radioFailed"))
                        else toast.say("radio", Tr.tf("player.radioReady", "n", String(d.added || 0)))
                    }
                    if (typeof Player !== "undefined") Player.refresh()
                }
            })
        }
    }

    function startRadio(seed) {
        if (!seed || !seed.artist) { if (toast) toast.show(Tr.t("player.radioFailed")); return }
        if (toast) toast.say("radio", Tr.t("player.radioStarting"))
        // Client preference set in the Discover tab: keep the queue endless.
        seed.continuous = (Sys.conf("radio-continuous", "0") === "1")
        Api.post(Api.apiBase + "/radio", seed, function(ok, d) {
            if (!ok || !d || d.success === false) {
                if (toast) toast.say("alert-circle", Tr.t("player.radioFailed"))
                return
            }
            radioPoll.tries = 0
            radioPoll.restart()
        })
    }

    // Now Playing artwork. For an inserted audio CD Lyrion only serves a generic
    // glyph (plugins/CDplayer/.../cdplayer_svg.png), so use the disc's Cover Art
    // Archive image — the same cover shown on the CD album card. The track url
    // (cdplay://…CDDBDiscid=…) is appended as a cache-buster so swapping the
    // disc reloads the cover instead of keeping the previous one.
    readonly property string npArtwork: Player.type === "CD"
        ? Api.srcBase + "/api/cd/cover?v=" + encodeURIComponent(Player.trackUrl)
        : Player.artworkUrl
}
