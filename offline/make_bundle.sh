#!/usr/bin/env bash
# Build an offline install bundle for a Windows x64 PC (Python 3.12) from any machine with internet.
#   bash offline/make_bundle.sh            -> offline/bundle/  (copy the whole repo to a USB stick)
# Uses $HTTPS_PROXY if set, e.g. HTTPS_PROXY=http://127.0.0.1:7890 bash offline/make_bundle.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
OUT="$HERE/bundle"
PYVER=3.12.8
mkdir -p "$OUT/wheelhouse"

cat "$ROOT/dxf_import/requirements-dxf.txt" > "$OUT/requirements-offline.txt"
printf '\nXlsxWriter\nopenpyxl\ncolorama\npytest\n' >> "$OUT/requirements-offline.txt"

PY="${PYTHON:-python3}"
"$PY" -m pip --version >/dev/null
"$PY" -m pip download -r "$OUT/requirements-offline.txt" -d "$OUT/wheelhouse" \
    --platform win_amd64 --python-version 3.12 --implementation cp --only-binary=:all: \
    ${HTTPS_PROXY:+--proxy "$HTTPS_PROXY"}

EXE="python-$PYVER-amd64.exe"
if [ ! -s "$OUT/$EXE" ]; then
    curl -fL ${HTTPS_PROXY:+-x "$HTTPS_PROXY"} -o "$OUT/$EXE" "https://www.python.org/ftp/python/$PYVER/$EXE"
fi

echo
echo "Bundle ready: $OUT"
ls "$OUT/wheelhouse" | wc -l | xargs echo "wheels:"
du -sh "$OUT" | cut -f1 | xargs echo "size:"
