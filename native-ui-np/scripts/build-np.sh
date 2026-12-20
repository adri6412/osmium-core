#!/bin/bash
# Builds the "Now Playing only" interface into build/np/, to be installed on the
# appliance (at /opt/hifi-np) and served by webui_server.py at /np. Same
# Qt->WebAssembly pipeline as scripts/build-site.sh, but with HIFI_NP_BUILD=1 so
# qt/prepare.py and scripts/build-payload.py produce the single-screen variant:
# only the Now Playing screen, with the controls that leave it removed, and the
# three backend services reached same-origin through the device's own proxy
# (/device/{api,src,lms}) instead of the demo's in-browser mocks.
#
#   build/np/
#     index.html          np.html: the full-screen Now Playing page (no discovery)
#     client/np-device.js the host bridge: live VU levels (SSE) + language
#     hifi-qt.{js,wasm}    the interface (Qt for WebAssembly)
#     app.pack.N          its QML (NP-patched), icons, VU looks, translations, fonts
#
#   OSMIUM     the Osmium checkout to build the interface from; defaults to the
#              directory that contains this native-ui-np (the parent dir), which
#              is the Osmium source root in both layouts — this interface nested
#              in the image repo today, and the shared `core/` submodule after
#              the split — so the build always tracks the code it ships beside,
#              not the demo's pinned SHA. Override OSMIUM only to build elsewhere.
#   TOOLCHAIN  see scripts/build-qt.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
OUT=build/np
export HIFI_NP_BUILD=1
export OSMIUM=${OSMIUM:-$(cd "$ROOT/.." && pwd)}
# Come in scripts/build-qt.sh: la toolchain (emsdk + host Qt gcc_64 + wasm).
TOOLCHAIN=${TOOLCHAIN:-$HOME/osmium/toolchain}
QT=$TOOLCHAIN/qt/6.8.2
echo "== Osmium (Now Playing build): $OSMIUM"

rm -rf "$OUT"
mkdir -p "$OUT/client"

# Guardia QML: i qml di /np viaggiano NON compilati dentro app.pack e il motore
# li interpreta a runtime nel browser, quindi un errore fatale (es. una proprietà
# assegnata due volte -> "Property value set multiple times") non fa fallire la
# build ma a runtime rende il tipo "unavailable" e annerisce /np. qmllint non lo
# vede; qmlcachegen (il compilatore QML) sì, perché è un errore di parsing. La
# guardia NON va fatta sui sorgenti su disco (sono puliti): build-payload.py
# RISCRIVE i qml (np_qml) e sono quei qml PATCHATI a finire nel pack. Perciò
# passiamo qmlcachegen a build-payload.py, che compila ogni file DOPO la patch e
# annulla la build se non parsa. (Era la trappola del /np nero: una patch che
# aggiungeva un secondo `visible:` passava ogni controllo e rompeva solo a
# runtime.) Senza toolchain la guardia si salta da sola.
_cachegen="$QT/gcc_64/libexec/qmlcachegen"
[ -x "$_cachegen" ] && export OSMIUM_QMLCACHEGEN="$_cachegen" \
    OSMIUM_QML_IMPORT="$QT/gcc_64/qml:$OSMIUM/native-ui-qt/qml" \
    || echo "qmlcachegen non trovato in $_cachegen — guardia QML saltata"

echo "== interface (Qt for WebAssembly)"
# `bash …` not `./…`: git may store these vendored scripts without the
# executable bit (core.fileMode=false), and the CI runner then can't exec them.
bash ./scripts/build-qt.sh
cp build/qt-build/hifi-qt.js build/qt-build/hifi-qt.wasm build/qt-build/qtloader.js "$OUT/"
python3 scripts/build-payload.py "$OSMIUM" "$OUT"

echo "== page and client"
cp site/np.html "$OUT/index.html"
cp client/np-device.js "$OUT/client/"
cp site/favicon.svg "$OUT/favicon.svg"
# PWA: installable as an app. The icon is the SVG mark (no rasteriser needed;
# browsers accept an SVG icon with sizes "any" for install).
cp site/manifest.webmanifest site/sw.js "$OUT/"

du -sh "$OUT"; du -sh "$OUT"/*
