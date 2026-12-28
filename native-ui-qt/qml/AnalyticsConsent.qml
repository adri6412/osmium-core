// Anonymous analytics consent, asked once per install after an OTA update.
//
// The kiosk shows a forced, double choice: first whether to turn Osmium's own
// anonymous statistics on, then whether to turn Lyrion's on. Both default to
// decline (a plain backdrop tap on a confirm declines), so nothing is collected
// without an explicit yes. A clean install never reaches this: the setup wizard
// records the choice and marks it answered, so `asked` is already true here.
//
// The server owns the consent state (api_server /analytics/consent): `asked`
// tells us whether the question has ever been answered on this install, and the
// POST mints the random install id on an Osmium opt-in and applies the Lyrion
// plugin. The kiosk and the web admin agree because both read the same state.
import QtQuick
import Hifi
import Hifi.Ui

Item {
    id: root
    // something else owns the screen (a dialog, a tour, the wizard, the
    // saver): the question waits for it to go
    property bool blocked: false
    property bool pending: false        // the question is waiting for the screen
    property bool yesOsm: false         // the Osmium answer, kept between the two dialogs

    function api(p) { return Api.apiBase + p }

    function check() {
        if (pending) return
        Api.get(api("/analytics/consent"), function(ok, d) {
            if (!ok || !d) return
            if (d.asked) return         // already answered on this install
            root.pending = true
            root.show()
        })
    }

    // the two dialogs in turn: Osmium first, then Lyrion, then record the choice
    function show() {
        if (!pending || blocked || !Ui.dialogs) return
        pending = false
        yesOsm = false
        Ui.dialogs.confirm(
            Tr.t("analytics.osmiumHelp"),
            Tr.t("analytics.yes"), false,
            function(yes) {
                root.yesOsm = !!yes
                lyrionSettle.restart()
            },
            Tr.t("analytics.no"))
    }
    function askLyrion() {
        if (!Ui.dialogs) return
        Ui.dialogs.confirm(
            Tr.t("analytics.lyrionHelp"),
            Tr.t("analytics.yes"), false,
            function(yes) {
                Api.post(root.api("/analytics/consent"),
                         { osmium: root.yesOsm, lyrion: !!yes, asked: true })
            },
            Tr.t("analytics.no"))
    }

    // a moment after the first dialog closes, so the second never lands on the
    // closing overlay of the first
    Timer { id: lyrionSettle; interval: 1500; onTriggered: root.askLyrion() }

    onBlockedChanged: if (!blocked) settle.restart()
    // a moment after the screen is free, so it never lands on a closing overlay
    Timer { id: settle; interval: 1500; onTriggered: root.show() }
    // at start (the API may still be coming up) and hourly, so an always-on
    // kiosk gets the question after an OTA even without a reboot
    Timer { interval: 20000; running: true; onTriggered: root.check() }
    Timer { interval: 3600000; running: true; repeat: true; onTriggered: root.check() }
}
