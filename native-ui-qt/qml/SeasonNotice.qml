// The seasonal Now Playing scene (the Christmas fireplace), announced once a
// season: a dialog the first time the kiosk is on from 25 December, while
// the scene is on offer (until 6 January). "Turn it on" picks it the way the
// chooser does, "Later" leaves things as they are; it stays among the
// animations either way.
//
// The server owns the calendar (api_server /nowplaying_animation: `seasonal`,
// `season`), so the kiosk and the web admin agree. The season already
// announced lives in <config>/season-notice-seen (the year it started in).
import QtQuick
import Hifi
import Hifi.Ui

Item {
    id: root
    // something else owns the screen (a dialog, a tour, the wizard, the
    // saver): the announcement waits for it to go
    property bool blocked: false
    readonly property string scene: "fireplace"
    property int pending: 0                  // the season waiting for the screen
    // Shown (or found already in use) once in this run: a belt-and-braces guard
    // on top of the season-notice-seen file. If that file cannot be written or
    // kept (a read-only or non-persistent config dir on some units), the hourly
    // check would otherwise re-raise the dialog every hour — this stops it.
    property bool announced: false

    function api(p) { return Api.apiBase + p }
    function seen(season) { announced = true; Sys.setConf("season-notice-seen", String(season)) }

    function check() {
        if (pending || announced) return
        Api.get(api("/nowplaying_animation"), function(ok, d) {
            if (!ok || !d || !d.season || !d.season.announce) return
            var season = d.season.season | 0
            if (!season) return
            if (Sys.conf("season-notice-seen", "") === String(season)) { root.announced = true; return }
            var on = false, se = d.seasonal || []
            for (var i = 0; i < se.length; i++) if (se[i].id === root.scene) on = true
            if (!on) return
            // already the one in use: nothing to announce
            if (d.animation === root.scene) { root.seen(season); return }
            root.pending = season
            root.show()
        })
    }
    function show() {
        if (!pending || blocked || !Ui.dialogs) return
        var season = pending
        pending = 0
        seen(season)
        Ui.dialogs.confirm(Tr.t("settings.animations.seasonNotice"), Tr.t("settings.animations.seasonOn"), false, function(yes) {
            if (!yes) return
            // the animation, and the meters off: it takes their place
            if (Player.vuEnabled) Api.post(root.api("/vu_meter"), { enable: false })
            Api.post(root.api("/nowplaying_animation"), { animation: root.scene })
            Player.npAnimation = root.scene
            Player.vuEnabled = false
        }, Tr.t("settings.animations.seasonLater"))
    }
    onBlockedChanged: if (!blocked) settle.restart()
    // a moment after the screen is free, so it never lands on a closing overlay
    Timer { id: settle; interval: 1500; onTriggered: root.show() }
    // at start (the API may still be coming up) and every hour: a kiosk that
    // is always on gets it on Christmas morning
    Timer { interval: 20000; running: true; onTriggered: root.check() }
    Timer { interval: 3600000; running: true; repeat: true; onTriggered: root.check() }
}
