#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
build="$PWD/.build"
pin=fadd40befee787a97b4fa8991a329994d1fbb549
source_dir="$build/aventproxy-$pin"
mkdir -p "$build"
if [[ ! -d "$source_dir" ]]; then
    curl -fsSL "https://codeload.github.com/thekoma/aventproxy/tar.gz/$pin" -o "$build/avent.tgz"
    tar -xzf "$build/avent.tgz" -C "$build"
fi
if [[ ! -x "$build/go/bin/go" ]]; then
    curl -fsSL https://go.dev/dl/go1.26.12.darwin-arm64.tar.gz -o "$build/go.tgz"
    (cd "$build" && echo '8b4ad658d0e26c675a8ea1577dd19720e0abaa71d1b74745fb780e271889674d  go.tgz' | shasum -a 256 -c -)
    tar -xzf "$build/go.tgz" -C "$build"
fi
(cd "$source_dir/avent-webrtc-bridge" && GOTOOLCHAIN=local "$build/go/bin/go" build -trimpath -o "$build/bridge" .)
if [[ ! -x "$build/venv/bin/python" ]]; then uv venv --managed-python --python 3.12 "$build/venv"; fi
mkdir -p "$build/client"
for module in api const payload redact region; do
    cp "$source_dir/custom_components/philips_avent/$module.py" "$build/client/"
done
py="$build/venv/bin/python"
uv pip sync --python "$py" requirements.lock
cp "$("$py" -c 'import imageio_ffmpeg as f; print(f.get_ffmpeg_exe())')" "$build/video-decoder"
iconset="$build/NurseryView.iconset"
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
    sips -Z "$size" assets/nursery-view.png --out "$iconset/icon_${size}x${size}.png" >/dev/null
    sips -Z "$((size * 2))" assets/nursery-view.png --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset"
cp "$iconset/icon_128x128.png" "$build/nursery-view.png"

"$build/venv/bin/pyinstaller" --noconfirm --windowed --onedir --name 'Nursery View' \
    --icon "$build/NurseryView.icns" --add-data "$build/nursery-view.png:assets" \
    --osx-bundle-identifier ee.local.nursery-view --workpath "$build/freeze" --specpath "$build" \
    --paths "$build/client" \
    --add-binary "$build/bridge:." --add-binary "$build/video-decoder:." \
    --add-data "$source_dir/LICENSE:licenses/aventproxy" \
    --add-data "$source_dir/avent-webrtc-bridge/LICENSE:licenses/bridge" \
    --hidden-import Crypto.Cipher.PKCS1_v1_5 --hidden-import Crypto.PublicKey.RSA \
    "$PWD/nursery_view.py"

# PyInstaller defaults the macOS bundle version to 0.0.0.
version=0.2.1
app="$PWD/dist/Nursery View.app"
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$version" "$app/Contents/Info.plist"
codesign --force --sign - "$app"
