// "Keep this resolution?", after a switch to a size the monitor does not list
// (1024 x 600, #137): with no answer in ten seconds the previous one comes back.
//
// The switch restarts the kiosk, so the question belongs to the new process:
// it asks the server at start whether a choice is waiting. The server owns the
// way back (api_server /ui_resolution: `pending`, `seconds`) and does it on its
// own if this dialog never appears. It waits for nothing else on the screen:
// the countdown is the point.
import QtQuick
import Hifi
import Hifi.Ui

Item {
    id: root
    property int seconds: 0
    property int tries: 0
    property bool answered: true

    readonly property string url: Api.apiBase + "/ui_resolution"

    function check() {
        Api.get(url, function(ok, d) {
            // the API may still be coming up
            if (!ok || !d || !Ui.dialogs) { if (++root.tries < 30) retry.restart(); return }
            if (d.pending) root.show(d.seconds | 0 || 10)
        })
    }
    function show(from) {
        seconds = from
        answered = false
        Ui.dialogs.confirm(Tr.t("settings.uiResolution.keepQuestion"), Tr.t("settings.uiResolution.keep"), false,
                           function(yes) { root.answer(!!yes) }, backLabel())
        Api.post(url, { shown: true })
        tick.restart()
    }
    function backLabel() { return Tr.t("settings.uiResolution.goBack") + " (" + seconds + ")" }
    function answer(keep) {
        if (answered) return
        answered = true
        tick.stop()
        Api.post(url, { confirm: keep })
    }

    Timer { id: retry; interval: 1000; onTriggered: root.check() }
    Timer {
        id: tick; interval: 1000; repeat: true
        onTriggered: {
            root.seconds--
            // finishOk closes the dialog and calls answer(false); the second
            // call covers a dialog that another one has replaced
            if (root.seconds > 0) { if (root.mine()) Ui.dialogs.cancelLabel = root.backLabel(); return }
            if (root.mine()) Ui.dialogs.finishOk(false)
            root.answer(false)
        }
    }
    function mine() { return Ui.dialogs.kind === 1 && Ui.dialogs.body === Tr.t("settings.uiResolution.keepQuestion") }
    Component.onCompleted: retry.restart()
}
