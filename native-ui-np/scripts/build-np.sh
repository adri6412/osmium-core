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
# vede; qmlcachegen (il compilatore QML) sì, perché è un errore di parsing. Qui
# proviamo a compilare ogni sorgente e falliamo se ne emerge un "error:". Gli
# import dei tipi custom (Hifi.Ui: Theme/Player/Vu/Tr, iniettati dall'host) non
# si risolvono qui, ma sono solo warning: gli errori di struttura escono lo stesso.
echo "== guardia QML (qmlcachegen: becca errori di parsing fatali)"
_cachegen="$QT/gcc_64/libexec/qmlcachegen"
if [ -x "$_cachegen" ]; then
    _qml_bad=0
    for _f in "$OSMIUM"/native-ui-qt/qml/*.qml; do
        _o=$("$_cachegen" -I "$QT/gcc_64/qml" -I "$OSMIUM/native-ui-qt/qml" \
             --resource-path "/$(basename "$_f")" -o /dev/null "$_f" 2>&1) || true
        if printf '%s' "$_o" | grep -q 'error:'; then
            echo "::error::QML fatale in $(basename "$_f"): $(printf '%s' "$_o" | grep 'error:' | head -1)" >&2
            _qml_bad=1
        fi
    done
    [ "$_qml_bad" = 0 ] || { echo "guardia QML: build annullata"; exit 1; }
    echo "guardia QML: nessun errore fatale"
else
    echo "qmlcachegen non trovato in $_cachegen — guardia saltata"
fi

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
