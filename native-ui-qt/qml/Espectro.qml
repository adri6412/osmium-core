// "Spettro" Now Playing scene: a spectrum analyser with nine styles.
//
// Built-in scene (same contract as AnimCd / AnimFire). The bands come straight
// from `spectrum` (Vu.spectrum: 16 bands 40 Hz-16 kHz, 0..100, empty when there
// is none) — fed by NpAnimation's Binding — so it works for PCM and for DSD
// alike (the VU daemon now decodes a spectrum from the DSD envelope too) with
// no helper service. Adapted from the standalone "espectro" analyser, whose
// styles are drawn here verbatim; only the data source changed (it used to poll
// an HTTP service on 127.0.0.1:9012).
//
// The dense styles ask for up to 96 bands: those are interpolated from the 16
// the host provides. The L/R side meters — and the ESPELHO (mirror) style, top
// half vs bottom half — follow the real per-channel spectra (Vu.spectrumLeft /
// Vu.spectrumRight) when the daemon sends them; with only the combined spectrum
// (a mono source, or an older daemon) both sides fall back to its overall
// energy, so they move together as before.
//
// Tap the right half: next style; the left half: previous. The chosen style is
// remembered (Sys.configDir/espectro-style). A single 30 Hz timer, running only
// while the scene is visible and something is moving.
import QtQuick
import Hifi.Ui

Item {
    id: root
    // entradas que o Osmium fornece a toda cena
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
    // le bande dello spettro: 16 valori 0..100 (gravi->acuti), [] quando non
    // ce ne sono (fermo / Bluetooth). Alimentata da NpAnimation (Vu.spectrum).
    property var spectrum: []
    // quando >= 0, la scena usa quello stile e basta: niente persistenza, niente
    // tap per ciclare. Serve alle anteprime del selettore (una card per stile).
    property int fixedStyle: -1
    // lo stile scelto, condiviso col server (SPECTRUM_STYLES) e con
    // Player.spectrumStyle; vuoto => ripiego sul vecchio file locale. In scena
    // (live, fixedStyle<0) il tocco cicla gli stili e li salva via `action`,
    // che NpAnimation inoltra a /spectrum_style e a Player.spectrumStyle.
    property string styleId: ""
    signal action(string name, string value)

    // `id` is the stable style id shared with the server (SPECTRUM_STYLES in
    // api_server.py) and with Player.spectrumStyle; the order must match.
    readonly property var estilos: [
        { id: "neon",     nome: "NEON",     n: 32, vao: 0.26, topo: "#7ffcff", base: "#0a8fd0", pico: "#ffffff", modo: "lr" },
        { id: "fogo",     nome: "FOGO",     n: 64, vao: 0.22, topo: "#ffb02e", base: "#e0122a", pico: "#3dffa8", modo: "reflexo" },
        { id: "espelho",  nome: "ESPELHO",  n: 48, vao: 0.28, topo: "#b8fff0", base: "#12d8a4", pico: "#2bff9a", modo: "espelho" },
        { id: "arco",     nome: "ARCO-ÍRIS", n: 96, vao: 0.0, topo: "",        base: "",        pico: "#ff4d6d", modo: "arco" },
        { id: "prata",    nome: "PRATA",    n: 20, vao: 0.24, topo: "#ffffff", base: "#8fb4d8", pico: "#ff3b4e", modo: "reflexo" },
        { id: "estrelas", nome: "ESTRELAS", n: 40, modo: "estrelas" },
        { id: "montanha", nome: "MONTANHA", n: 64, modo: "montanha" },
        { id: "pontos",   nome: "PONTOS",   n: 48, modo: "pontos" },
        { id: "capsulas", nome: "CÁPSULAS", n: 44, modo: "capsulas" }
    ]
    function indexOfStyle(sid) {
        for (var i = 0; i < estilos.length; i++) if (estilos[i].id === sid) return i
        return -1
    }
    readonly property bool tela: ["estrelas", "montanha", "pontos", "capsulas"].indexOf(e.modo) >= 0
    property real tempo: 3
    property int estilo: 0
    readonly property var e: estilos[estilo]
    readonly property real dbMin: -60
    readonly property real dbMax: 0

    // bande per-canale (16, 0..100): vuote quando il demone manda solo lo
    // spettro combinato `spectrum` (sorgente mono o demone vecchio).
    property var spectrumLeft: []
    property var spectrumRight: []

    property var alvo: []           // ultimo dB por banda (semimetade de cima)
    property var nivel: []          // dB desenhado, com subida e descida suaves
    property var pico: []
    property var picoAte: []
    // metade de baixo do espelho: L in cima, R in basso quando ci sono i due
    // canali; altrimenti ricopia alvo/nivel/pico (specchio mono come prima).
    property var alvoB: []
    property var nivelB: []
    property var picoB: []
    property var picoBAte: []
    property real alvoL: -90
    property real alvoR: -90
    property real nivelL: -90
    property real nivelR: -90
    property real antes: 0

    // La scena vive di Vu.spectrum: il demone VU manda i frame solo quando
    // Vu.active e' vero. Non lo accende la scena (lo faceva, ma andava in
    // conflitto con l'host): lo tiene acceso NowPlaying finche' una scena che
    // legge il demone e' in scena (vedi il Binding su Vu in NowPlaying.qml), sia
    // nel pannello che a schermo intero, cosi' lo spettro si muove in PCM e DSD.

    readonly property string arquivoEstilo: Sys.configDir + "/espectro-style"

    function frac(db) { return Math.max(0, Math.min(1, (db - dbMin) / (dbMax - dbMin))) }

    function zerar() {
        var a = [], b = [], c = [], d = [], ab = [], bb = [], cb = [], db = []
        for (var i = 0; i < e.n; i++) {
            a.push(-90); b.push(-90); c.push(-90); d.push(0)
            ab.push(-90); bb.push(-90); cb.push(-90); db.push(0)
        }
        alvo = a; nivel = b; pico = c; picoAte = d
        alvoB = ab; nivelB = bb; picoB = cb; picoBAte = db
        alvoL = alvoR = nivelL = nivelR = -90
    }
    function exemplo() {            // pose parada das miniaturas
        zerar()
        for (var i = 0; i < e.n; i++) {
            var x = i / e.n
            nivel[i] = -14 - 30 * x + 7 * Math.sin(i * 0.9) + 4 * Math.sin(i * 2.3)
            pico[i] = nivel[i] + 6
            nivelB[i] = nivel[i]; picoB[i] = pico[i]   // specchio simmetrico nella miniatura
        }
        nivelL = -9; nivelR = -11
        pintar()
    }
    function pintar() {
        for (var i = 0; i < barras.count; i++) {
            var it = barras.itemAt(i)
            if (it) {
                it.v = frac(nivel[i]); it.p = frac(pico[i])
                it.vR = frac(nivelB[i]); it.pR = frac(picoB[i])
            }
        }
        barraL.v = frac(nivelL); barraR.v = frac(nivelR)
        if (tela) frenteC.requestPaint()
    }
    // un valore 0..100 interpolato dalle 16 bande di `s`, a frac01 in [0,1]
    function lerBandaDe(s, frac01) {
        var m = s.length - 1
        if (m <= 0) return s.length ? s[0] : 0
        var x = Math.max(0, Math.min(1, frac01)) * m
        var i = Math.floor(x), f = x - i
        if (i >= m) return s[m]
        return s[i] + (s[i + 1] - s[i]) * f
    }
    function lerBanda(frac01) { return lerBandaDe(root.spectrum, frac01) }
    // riempie dest[0..n) in dB interpolando le 16 bande 0..100 di `s`
    function bandasEmDb(s, dest, n) {
        for (var j = 0; j < n; j++) {
            var v = lerBandaDe(s, n <= 1 ? 0 : j / (n - 1))
            dest[j] = dbMin + (v / 100) * (dbMax - dbMin)
        }
    }
    // energia complessiva (dB) delle bande di `s`, o null se `s` e' vuoto
    function energiaDb(s) {
        if (!s || s.length === 0) return null
        var n = root.e.n, soma = 0, mx = 0
        for (var j = 0; j < n; j++) {
            var v = lerBandaDe(s, n <= 1 ? 0 : j / (n - 1))
            soma += v; if (v > mx) mx = v
        }
        var energia = Math.min(100, 0.5 * mx + 0.5 * soma / n)
        return dbMin + (energia / 100) * (dbMax - dbMin)
    }
    // riempie le bande (alvo = meta' di cima, alvoB = meta' di sotto dello
    // specchio) e i misuratori laterali L/R. Con i canali veri (spectrumLeft/
    // Right) lo specchio diventa L in cima / R in basso e i misuratori seguono i
    // due canali; senza, entrambi seguono lo spettro combinato (come prima).
    function amostrar() {
        var s = root.spectrum, n = root.e.n
        if (alvo.length !== n || alvoB.length !== n) return
        var sl = root.spectrumLeft, sr = root.spectrumRight
        var temLR = sl && sl.length > 0 && sr && sr.length > 0
        if (!s || s.length === 0) {
            for (var i = 0; i < n; i++) { alvo[i] = -90; alvoB[i] = -90 }
            alvoL = alvoR = -90
            return
        }
        var espLR = plot.espelho && temLR
        bandasEmDb(espLR ? sl : s, alvo, n)
        bandasEmDb(espLR ? sr : s, alvoB, n)
        var dl = energiaDb(sl), dr = energiaDb(sr)
        if (dl !== null && dr !== null) { alvoL = dl; alvoR = dr }
        else alvoL = alvoR = energiaDb(s)
    }
    function passo() {
        var agora = Date.now(), dt = Math.max(0.001, Math.min(0.1, (agora - antes) / 1000))
        antes = agora
        tempo = agora / 1000 % 100000
        if (playing) amostrar()
        var sobe = 1 - Math.exp(-dt / 0.030), desce = 1 - Math.exp(-dt / 0.150), mexe = false
        function segue(v, a) { return v + (a - v) * (a > v ? sobe : desce) }
        for (var i = 0; i < nivel.length; i++) {
            var a = playing ? alvo[i] : -90
            nivel[i] = segue(nivel[i], a)
            if (nivel[i] >= pico[i]) { pico[i] = nivel[i]; picoAte[i] = agora + 900 }
            else if (agora > picoAte[i]) pico[i] = Math.max(-90, pico[i] - 28 * dt)
            if (nivel[i] > dbMin || pico[i] > dbMin) mexe = true
            var ab = playing ? alvoB[i] : -90
            nivelB[i] = segue(nivelB[i], ab)
            if (nivelB[i] >= picoB[i]) { picoB[i] = nivelB[i]; picoBAte[i] = agora + 900 }
            else if (agora > picoBAte[i]) picoB[i] = Math.max(-90, picoB[i] - 28 * dt)
            if (nivelB[i] > dbMin || picoB[i] > dbMin) mexe = true
        }
        nivelL = segue(nivelL, playing ? alvoL : -90)
        nivelR = segue(nivelR, playing ? alvoR : -90)
        pintar()
        if (!playing && !mexe && nivelL <= dbMin && nivelR <= dbMin) relogio.stop()
    }
    function ligar() {
        if (live && active && playing && !relogio.running) { antes = Date.now(); relogio.start() }
    }
    function salvarEstilo() {
        try { Sys.writeLine(arquivoEstilo, "" + estilo) } catch (err) {}
    }
    function trocar(d) {
        if (fixedStyle >= 0) return      // anteprima a stile fisso: niente ciclo
        estilo = (estilo + d + estilos.length) % estilos.length
        zerar(); pintar(); aviso.restart()
        // lo stile scelto va salvato sul device (/spectrum_style) e riflesso in
        // Player.spectrumStyle: lo fa NpAnimation ricevendo questo segnale.
        if (live) action("spectrumStyle", estilos[estilo].id)
        else salvarEstilo()
    }
    // anteprima a stile fisso: cambia solo fixedStyle -> sposta lo stile a caldo
    onFixedStyleChanged: {
        if (fixedStyle < 0 || fixedStyle >= estilos.length || fixedStyle === estilo) return
        estilo = fixedStyle
        if (!live) exemplo()
        else { zerar(); pintar() }
    }
    // lo stile arriva da Player.spectrumStyle via NpAnimation: applicalo a caldo
    function applyStyleId() {
        if (fixedStyle >= 0) return
        var i = indexOfStyle(styleId)
        if (i < 0 || i === estilo) return
        estilo = i
        if (!live) exemplo()
        else { zerar(); pintar() }
    }
    onStyleIdChanged: applyStyleId()
    onPlayingChanged: ligar()
    onActiveChanged: { if (active) ligar(); else { relogio.stop(); if (live) { zerar(); pintar() } } }
    // lo spettro cambia a ogni frame: se qualcosa suona ma il timer si era
    // fermato (barre a riposo), rimettilo in moto
    onSpectrumChanged: if (live && active && playing && !relogio.running) ligar()
    Component.onCompleted: {
        if (fixedStyle >= 0 && fixedStyle < estilos.length) estilo = fixedStyle
        else {
            var i = indexOfStyle(styleId)   // scelta corrente (Player.spectrumStyle)
            if (i >= 0) estilo = i
            else {                           // ripiego: vecchio file locale
                var s = parseInt(Sys.readFile(arquivoEstilo))
                if (!isNaN(s) && s >= 0 && s < estilos.length) estilo = s
            }
        }
        if (!live) { exemplo(); return }
        zerar()
        ligar()
    }
    Timer { id: relogio; interval: 33; repeat: true; onTriggered: root.passo() }
    Timer { id: aviso; interval: 1800 }

    // ── moldura: contorno neon feito de bordas translucidas ───────────────
    readonly property real s: Math.max(0.35, Math.min(width / 1000, height / 530))
    Repeater {
        model: 5
        Rectangle {
            required property int index
            anchors.fill: parent; anchors.margins: (6 - index * 1.4) * root.s
            radius: (22 + index * 1.4) * root.s; color: "transparent"
            border.width: (2 + index * 2.8) * root.s; border.color: Qt.rgba(0.12, 0.55, 1, 0.13)
        }
    }
    Rectangle {
        id: painel
        anchors.fill: parent; anchors.margins: 8 * root.s
        radius: 20 * root.s; border.width: Math.max(1, 2 * root.s); border.color: "#43b4ff"
        gradient: Gradient {
            GradientStop { position: 0; color: "#071338" }
            GradientStop { position: 0.75; color: "#040a20" }
            GradientStop { position: 1; color: "#030613" }
        }
    }

    // ── area do grafico ───────────────────────────────────────────────────
    Item {
        id: plot
        readonly property bool espelho: root.e.modo === "espelho"
        readonly property real pe: root.e.modo === "lr" ? 84 : root.e.modo === "reflexo" ? 92 : 48
        x: 66 * root.s; y: 46 * root.s
        width: root.width - x - 34 * root.s
        height: root.height - y - pe * root.s
        readonly property real chao: espelho ? height / 2 : height      // linha de -60 dB
        readonly property real alt: chao                                // altura util da escala

        Repeater {      // linhas de dB
            model: root.tela ? 0 : 7
            Item {
                required property int index
                width: plot.width; y: index * plot.alt / 6
                Rectangle { width: parent.width; height: 1; color: index === 0 ? "#ff4468" : "#5fa8ff"; opacity: index === 0 ? 0.8 : 0.16 }
                Text {
                    anchors.right: parent.left; anchors.rightMargin: 9 * root.s; anchors.verticalCenter: parent.top
                    visible: !plot.espelho || index % 2 === 0
                    text: index === 0 ? "0 dB" : "−" + index * 10
                    color: index === 0 ? "#ff6d88" : "#9cc4ee"; font.pixelSize: Math.max(7, 14 * root.s)
                }
            }
        }
        Repeater {      // linhas de dB speculari: meta' di sotto (canale R), solo espelho
            model: plot.espelho ? 7 : 0
            Item {
                required property int index
                width: plot.width; y: plot.chao + index * plot.alt / 6
                // il centro (index 0 = -60) e' gia' la riga bianca e la scala di sopra
                Rectangle { visible: index !== 0; width: parent.width; height: 1
                            color: index === 6 ? "#ff4468" : "#5fa8ff"; opacity: index === 6 ? 0.8 : 0.16 }
                Text {
                    anchors.right: parent.left; anchors.rightMargin: 9 * root.s; anchors.verticalCenter: parent.top
                    visible: index % 2 === 0 && index !== 0
                    text: index === 6 ? "0 dB" : "−" + (60 - index * 10)
                    color: index === 6 ? "#ff6d88" : "#9cc4ee"; font.pixelSize: Math.max(7, 14 * root.s)
                }
            }
        }
        Repeater {      // linhas de frequencia
            model: root.tela ? [] : [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
            Item {
                required property var modelData
                x: plot.width * Math.log(modelData / 20) / Math.log(1000)
                height: plot.height
                Rectangle { width: 1; height: parent.height; color: "#5fa8ff"; opacity: 0.12 }
                Text {
                    anchors.horizontalCenter: parent.left; y: plot.height + 6 * root.s
                    text: modelData >= 1000 ? modelData / 1000 + "k" : modelData
                    color: "#9cc4ee"; font.pixelSize: Math.max(7, 14 * root.s)
                }
            }
        }

        Repeater {
            id: barras
            model: root.tela ? 0 : root.e.n
            Item {
                id: b
                required property int index
                property real v: 0
                property real p: 0
                property real vR: 0          // meta' di sotto dello specchio (canale R)
                property real pR: 0
                readonly property bool arco: root.e.modo === "arco"
                readonly property color cor: Qt.hsva(0.50 - 0.50 * index / root.e.n, 0.85, 1, 1)
                readonly property real passoX: plot.width / root.e.n
                // o arco nao tem vao: a largura cobre o arredondamento
                x: arco ? Math.floor(index * passoX) : index * passoX + passoX * root.e.vao / 2
                width: arco ? Math.floor((index + 1) * passoX) - x : passoX * (1 - root.e.vao)
                height: plot.height
                Rectangle {
                    y: plot.chao - height; width: parent.width; height: b.v * plot.alt
                    gradient: Gradient {
                        GradientStop { position: 0; color: b.arco ? b.cor : root.e.topo }
                        GradientStop { position: 1; color: b.arco ? Qt.darker(b.cor, 2.4) : root.e.base }
                    }
                }
                Rectangle {     // pico
                    visible: b.p > 0.004
                    y: plot.chao - b.p * plot.alt - height; width: parent.width; height: Math.max(1.5, 3 * root.s)
                    color: root.e.pico
                }
                Rectangle {     // metade de baixo do espelho (canale R quando stereo)
                    visible: plot.espelho
                    y: plot.chao; width: parent.width; height: plot.espelho ? b.vR * plot.alt : 0
                    gradient: Gradient {
                        GradientStop { position: 0; color: root.e.base || "#000000" }
                        GradientStop { position: 1; color: root.e.topo || "#000000" }
                    }
                }
                Rectangle {     // pico della meta' di sotto (canale R)
                    visible: plot.espelho && b.pR > 0.004
                    y: plot.chao + b.pR * plot.alt; width: parent.width; height: Math.max(1.5, 3 * root.s)
                    color: root.e.pico
                }
                Rectangle {     // reflexo, abaixo dos numeros
                    visible: root.e.modo === "reflexo"
                    y: plot.height + 28 * root.s; width: parent.width
                    height: visible ? Math.min(44 * root.s, b.v * plot.alt * 0.16) : 0
                    opacity: 0.38
                    gradient: Gradient {
                        GradientStop { position: 0; color: root.e.base || "#000000" }
                        GradientStop { position: 1; color: "transparent" }
                    }
                }
            }
        }
        Rectangle { visible: !root.tela; y: plot.chao - 1; width: parent.width; height: Math.max(1, 2 * root.s); color: "#e8f6ff"; opacity: 0.85 }
        // specchio: dice quale meta' e' quale canale (sopra = L, sotto = R)
        Text {
            visible: plot.espelho; x: 8 * root.s; y: 4 * root.s
            text: "L"; color: root.e.topo; opacity: 0.85; font.bold: true
            font.pixelSize: Math.max(11, 20 * root.s); font.letterSpacing: 2 * root.s
        }
        Text {
            visible: plot.espelho; x: 8 * root.s; y: plot.height - height - 4 * root.s
            text: "R"; color: root.e.topo; opacity: 0.85; font.bold: true
            font.pixelSize: Math.max(11, 20 * root.s); font.letterSpacing: 2 * root.s
        }
    }

    // ── estilos em Canvas ─────────────────────────────────────────────────
    QtObject {
        id: telas
        // Estilos desenhados em Canvas: estrelas, montanha, pontos e capsulas.
        // fundo(): partes fixas, pintadas so ao trocar de estilo ou tamanho.
        // frente(): o que se mexe, pintado a cada quadro.

        property var freq: [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]

        function rgba(r, g, b, a) { return "rgba(" + Math.round(r) + "," + Math.round(g) + "," + Math.round(b) + "," + a + ")" }
        function hsla(h, s, l, a) {        // h em graus, s e l de 0 a 1
            var c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs((h / 60) % 2 - 1)), m = l - c / 2, r, g, b
            if (h < 60) { r = c; g = x; b = 0 } else if (h < 120) { r = x; g = c; b = 0 }
            else if (h < 180) { r = 0; g = c; b = x } else if (h < 240) { r = 0; g = x; b = c }
            else if (h < 300) { r = x; g = 0; b = c } else { r = c; g = 0; b = x }
            return rgba((r + m) * 255, (g + m) * 255, (b + m) * 255, a)
        }
        // pontos pseudoaleatorios fixos, iguais a cada abertura
        function sementes(n, semente) {
            var v = [], s = semente
            function rnd() { s += 1; var q = Math.sin(s * 12.9898 + semente * 78.233) * 43758.5453; return q - Math.floor(q) }
            for (var i = 0; i < n; i++) v.push({ x: rnd(), y: rnd(), r: rnd(), f: rnd() * 6.283, v: 0.3 + rnd() })
            return v
        }
        property var estrelas: sementes(170, 7)
        property var particulasV: sementes(240, 11)

        // area do grafico em cada estilo
        function area(modo, w, h, s) {
            if (modo === "estrelas") return { x: 92 * s, y: 54 * s, w: w - 184 * s, h: h - 120 * s }
            if (modo === "montanha") return { x: 30 * s, y: 50 * s, w: w - 60 * s, h: h - 70 * s }
            if (modo === "pontos") return { x: 40 * s, y: 46 * s, w: w - 80 * s, h: h - 120 * s }
            return { x: 40 * s, y: 50 * s, w: w - 80 * s, h: h - 80 * s }
        }
        function moldura(ctx, w, h, s) {
            ctx.beginPath(); ctx.roundedRect(0, 0, w, h, 20 * s, 20 * s); ctx.clip()
        }
        function rotulos(ctx, a, s, y, cor) {
            ctx.fillStyle = cor; ctx.font = Math.max(8, Math.round(13 * s)) + "px sans-serif"; ctx.textAlign = "center"
            for (var i = 0; i < freq.length; i++) {
                var x = a.x + a.w * Math.log(freq[i] / 20) / Math.log(1000)
                ctx.fillText(freq[i] >= 1000 ? freq[i] / 1000 + "k" : "" + freq[i], x, y)
            }
        }

        function fundo(ctx, modo, w, h, s, n) {
            ctx.reset(); ctx.save(); moldura(ctx, w, h, s)
            var a = area(modo, w, h, s), g
            if (modo === "estrelas") {
                g = ctx.createLinearGradient(0, 0, 0, h); g.addColorStop(0, "#030716"); g.addColorStop(1, "#08183a")
                ctx.fillStyle = g; ctx.fillRect(0, 0, w, h)
                ctx.strokeStyle = "rgba(120,170,255,0.38)"; ctx.lineWidth = Math.max(1, 2 * s)
                ctx.beginPath(); ctx.roundedRect(a.x - 18 * s, 22 * s, a.w + 36 * s, a.h + 46 * s, 14 * s, 14 * s); ctx.stroke()
                rotulos(ctx, a, s, a.y + a.h + 32 * s, "rgba(190,215,255,0.8)")
                ctx.fillStyle = "rgba(190,215,255,0.8)"
                ctx.fillText("L", 36 * s, a.y + a.h + 32 * s); ctx.fillText("R", w - 36 * s, a.y + a.h + 32 * s)
            } else if (modo === "pontos") {
                g = ctx.createLinearGradient(0, 0, 0, h); g.addColorStop(0, "#151a28"); g.addColorStop(1, "#2a3043")
                ctx.fillStyle = g; ctx.fillRect(0, 0, w, h)
                var lin = linhas(a, n), dx = a.w / n, dy = a.h / lin, r = Math.min(dx, dy) * 0.36
                ctx.fillStyle = "rgba(255,255,255,0.07)"
                for (var i = 0; i < n; i++) for (var j = 0; j < lin; j++) {
                    ctx.beginPath(); ctx.arc(a.x + (i + 0.5) * dx, a.y + a.h - (j + 0.5) * dy, r, 0, 6.283); ctx.fill()
                }
                g = ctx.createLinearGradient(a.x, 0, a.x + a.w, 0); g.addColorStop(0, "#c23cff"); g.addColorStop(0.5, "#5a6cff"); g.addColorStop(1, "#38e6ff")
                ctx.fillStyle = g; ctx.fillRect(a.x, a.y + a.h + 34 * s, a.w, Math.max(2, 4 * s))
                rotulos(ctx, a, s, a.y + a.h + 24 * s, "rgba(225,232,255,0.85)")
            } else {
                ctx.fillStyle = "#000000"; ctx.fillRect(0, 0, w, h)
            }
            ctx.restore()
        }
        function linhas(a, n) { return Math.max(8, Math.round(a.h / (a.w / n))) }

        // v e p: niveis e picos de 0 a 1; l e r: canais; t: segundos; e: energia de 0 a 1
        function frente(ctx, modo, w, h, s, v, p, l, r, t, e) {
            ctx.reset(); ctx.save(); moldura(ctx, w, h, s)
            var a = area(modo, w, h, s), n = v.length, dx = a.w / n, i, x, y, k, g
            if (modo === "estrelas") {
                for (i = 0; i < estrelas.length; i++) {
                    k = estrelas[i]
                    var brilho = (0.25 + 0.55 * k.r) * (0.55 + 0.45 * Math.sin(t * (0.6 + k.v) + k.f))
                    var tam = (k.r > 0.9 ? 2.6 : 1.5) * s
                    ctx.fillStyle = rgba(225, 235, 255, brilho.toFixed(3))
                    ctx.fillRect(a.x - 18 * s + k.x * (a.w + 36 * s), 22 * s + k.y * (a.h + 46 * s), tam, tam)
                }
                var u = (t % 11) / 1.4                              // estrela cadente a cada 11 s
                if (u < 1) {
                    var x0 = a.x + a.w * (0.45 + 0.3 * u), y0 = a.y + a.h * (0.18 + 0.22 * u)
                    g = ctx.createLinearGradient(x0 - 150 * s, y0 - 70 * s, x0, y0)
                    g.addColorStop(0, "rgba(255,255,255,0)"); g.addColorStop(1, rgba(255, 255, 255, (1 - u).toFixed(2)))
                    ctx.strokeStyle = g; ctx.lineWidth = 2.2 * s
                    ctx.beginPath(); ctx.moveTo(x0 - 150 * s, y0 - 70 * s); ctx.lineTo(x0, y0); ctx.stroke()
                }
                g = ctx.createLinearGradient(0, a.y, 0, a.y + a.h); g.addColorStop(0, "#8ff6ff"); g.addColorStop(1, "#0a7fb4")
                var bw = dx * 0.66
                for (i = 0; i < n; i++) {
                    x = a.x + i * dx + (dx - bw) / 2
                    ctx.fillStyle = g; ctx.fillRect(x, a.y + a.h * (1 - v[i]), bw, a.h * v[i])
                    if (p[i] > 0.004) { ctx.fillStyle = "#ffffff"; ctx.fillRect(x, a.y + a.h * (1 - p[i]) - 6 * s, bw, 3.5 * s) }
                }
                var seg = 26, sh = a.h / seg
                for (var c = 0; c < 2; c++) {
                    var acesos = Math.round((c ? r : l) * seg), sx = c ? w - 46 * s : 26 * s
                    for (i = 0; i < seg; i++) {
                        ctx.fillStyle = i < acesos ? (i > seg - 4 ? "#ff5b7a" : "#3fdcff") : "rgba(80,120,170,0.22)"
                        ctx.fillRect(sx, a.y + a.h - (i + 1) * sh + 1.5 * s, 20 * s, sh - 3 * s)
                    }
                }
            } else if (modo === "montanha") {
                particulas(ctx, a, s, t, e, function (fx) { return hsla(85 + 20 * fx, 0.9, 0.62, 1) }, 0.35)
                // camada de tras: picos, mais escura
                curva(ctx, a, p, 0.92)
                g = ctx.createLinearGradient(0, a.y, 0, a.y + a.h); g.addColorStop(0, "rgba(150,220,50,0.55)"); g.addColorStop(1, "rgba(40,90,0,0.08)")
                ctx.fillStyle = g; ctx.fill()
                curva(ctx, a, v, 0.92)
                g = ctx.createLinearGradient(0, a.y, 0, a.y + a.h)
                g.addColorStop(0, "rgba(236,255,160,0.98)"); g.addColorStop(0.45, "rgba(150,222,40,0.9)"); g.addColorStop(1, "rgba(40,96,0,0.25)")
                ctx.fillStyle = g; ctx.fill()
                curva(ctx, a, v, 0.92, true)
                ctx.strokeStyle = "rgba(160,255,60,0.35)"; ctx.lineWidth = 9 * s; ctx.stroke()
                ctx.strokeStyle = "rgba(246,255,210,0.95)"; ctx.lineWidth = 2.4 * s; ctx.stroke()
            } else if (modo === "pontos") {
                var lin = linhas(a, n), dy = a.h / lin, rr = Math.min(dx, dy) * 0.36
                for (i = 0; i < n; i++) {
                    var f = i / Math.max(1, n - 1), cor = f < 0.5 ? mistura([150, 60, 255], [70, 100, 255], f * 2) : mistura([70, 100, 255], [56, 230, 255], f * 2 - 2 * 0.5)
                    var on = Math.round(v[i] * lin)
                    x = a.x + (i + 0.5) * dx
                    for (var j = 0; j < on; j++) {
                        ctx.fillStyle = rgba(cor[0], cor[1], cor[2], (0.75 + 0.25 * j / lin).toFixed(2))
                        ctx.beginPath(); ctx.arc(x, a.y + a.h - (j + 0.5) * dy, rr, 0, 6.283); ctx.fill()
                    }
                    var pj = Math.ceil(p[i] * lin)
                    if (pj > on && p[i] > 0.004) {
                        ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.arc(x, a.y + a.h - (pj - 0.5) * dy, rr * 0.8, 0, 6.283); ctx.fill()
                    }
                }
            } else {                                                // capsulas
                particulas(ctx, a, s, t, e, function (fx) { return hsla(60 + 125 * fx, 0.95, 0.6, 1) }, 0.55)
                var pw = dx * 0.62, raio = pw / 2
                for (i = 0; i < n; i++) {
                    var fx = i / Math.max(1, n - 1), hue = 60 + 125 * fx
                    x = a.x + i * dx + (dx - pw) / 2
                    var alt = Math.max(pw, v[i] * a.h), topo = a.y + a.h - alt
                    ctx.fillStyle = hsla(hue, 0.95, 0.55, 0.95)
                    ctx.beginPath(); ctx.roundedRect(x, topo, pw, alt, raio, raio); ctx.fill()
                    ctx.fillStyle = "rgba(255,255,255,0.28)"
                    ctx.beginPath(); ctx.roundedRect(x + pw * 0.2, topo + raio * 0.5, pw * 0.22, Math.max(1, alt - raio), pw * 0.11, pw * 0.11); ctx.fill()
                    var py = a.y + a.h - Math.max(pw, p[i] * a.h) - raio * 1.4
                    if (p[i] * a.h > alt + raio) {
                        ctx.fillStyle = hsla(hue, 0.9, 0.65, 0.8)
                        ctx.beginPath(); ctx.arc(x + raio, py, raio * 0.9, 0, 6.283); ctx.fill()
                    }
                }
            }
            ctx.restore()
        }
        function mistura(a, b, f) { return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f] }
        function curva(ctx, a, v, alt, aberta) {
            var n = v.length, dx = a.w / (n - 1), base = a.y + a.h
            var px = a.x, py = base - v[0] * a.h * alt
            ctx.beginPath()
            if (aberta) ctx.moveTo(px, py); else { ctx.moveTo(a.x, base); ctx.lineTo(px, py) }
            for (var i = 1; i < n; i++) {
                var x = a.x + i * dx, y = base - v[i] * a.h * alt
                ctx.quadraticCurveTo(px, py, (px + x) / 2, (py + y) / 2)
                px = x; py = y
            }
            ctx.lineTo(px, py)
            if (!aberta) { ctx.lineTo(a.x + a.w, base); ctx.closePath() }
        }
        function particulas(ctx, a, s, t, e, cor, sobe) {
            for (var i = 0; i < particulasV.length; i++) {
                var k = particulasV[i]
                var y = k.y - t * 0.018 * k.v * sobe; y -= Math.floor(y)
                var brilho = (0.45 + 0.9 * e) * (0.4 + 0.6 * Math.abs(Math.sin(t * k.v + k.f))) * (0.35 + 0.65 * k.r)
                var tam = (1.8 + 3.2 * k.r) * s
                var x = a.x + (k.x + 0.012 * Math.sin(t * 0.7 + k.f)) * a.w
                ctx.globalAlpha = Math.min(1, brilho)
                ctx.fillStyle = cor(k.x)
                ctx.fillRect(x, a.y - 20 * s + y * (a.h + 20 * s), tam, tam)
            }
            ctx.globalAlpha = 1
        }
    }
    Canvas {
        id: fundoC
        anchors.fill: painel; visible: root.tela
        renderStrategy: Canvas.Cooperative
        onPaint: if (root.tela) telas.fundo(getContext("2d"), root.e.modo, width, height, root.s, root.e.n)
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onAvailableChanged: requestPaint()
        Connections { target: root; function onEstiloChanged() { fundoC.requestPaint() } }
    }
    Canvas {
        id: frenteC
        anchors.fill: painel; visible: root.tela
        renderStrategy: Canvas.Cooperative
        onAvailableChanged: requestPaint()
        onPaint: {
            if (!root.tela) return
            var v = [], p = [], soma = 0
            for (var i = 0; i < root.e.n; i++) {
                v.push(root.frac(root.nivel[i] === undefined ? -90 : root.nivel[i]))
                p.push(root.frac(root.pico[i] === undefined ? -90 : root.pico[i]))
                soma += v[i]
            }
            telas.frente(getContext("2d"), root.e.modo, width, height, root.s, v, p,
                         root.frac(root.nivelL), root.frac(root.nivelR), root.tempo, Math.min(1, 1.6 * soma / Math.max(1, v.length)))
        }
    }

    // ── niveis L e R ──────────────────────────────────────────────────────
    component Faixa: Item {
        property real v: 0
        property string nome: ""
        x: plot.x; width: plot.width; height: 13 * root.s
        visible: root.e.modo === "lr"
        Text { anchors.right: parent.left; anchors.rightMargin: 9 * root.s; anchors.verticalCenter: parent.verticalCenter
               text: parent.nome; color: "#9cc4ee"; font.pixelSize: Math.max(7, 13 * root.s) }
        Rectangle { anchors.fill: parent; color: "#0c2350" }
        Rectangle {
            width: parent.width * parent.v; height: parent.height
            gradient: Gradient { orientation: Gradient.Horizontal
                GradientStop { position: 0; color: "#0a8fd0" } GradientStop { position: 1; color: "#7ffcff" } }
        }
        Rectangle { x: parent.width * 0.95; width: 2 * root.s; height: parent.height; color: "#ff4468" }
    }
    Faixa { id: barraL; nome: "L"; y: root.height - 52 * root.s }
    Faixa { id: barraR; nome: "R"; y: root.height - 34 * root.s }

    Text {
        anchors.horizontalCenter: parent.horizontalCenter
        // in "estrelas" la cornice parte piu' in alto: titolo un filo piu' giu'
        // cosi' non finisce proprio sulla riga della cornice (idem la scala).
        y: (root.e.modo === "estrelas" ? 30 : 19) * root.s
        // la targhetta col nome stile serve solo nella scena a ciclo (per sapere
        // su quale stile si e' arrivati); nelle scene fisse e' superflua.
        visible: root.fixedStyle < 0
        text: root.e.nome; color: "#bfe4ff"; opacity: aviso.running ? 1 : 0.55
        font.pixelSize: Math.max(7, 15 * root.s); font.bold: true; font.letterSpacing: 4 * root.s
    }
    // il tocco cicla gli stili solo nella scena legacy a ciclo; nelle nove scene
    // fisse non intercetta nulla, cosi' il tocco sul Now Playing fa il suo corso.
    MouseArea {
        anchors.fill: parent; enabled: root.live && root.fixedStyle < 0
        onClicked: (m) => root.trocar(m.x >= width / 2 ? 1 : -1)
    }
}
