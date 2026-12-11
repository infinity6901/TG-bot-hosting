#!/usr/bin/env bash
set -euo pipefail

APK="${1:?Usage: verify-apk.sh <path-to-apk>}"
[[ -s "$APK" ]] || { echo "APK is missing or empty: $APK"; exit 1; }

BUILD_TOOLS=$(find "${ANDROID_SDK_ROOT:-${ANDROID_HOME:-/usr/local/lib/android/sdk}}/build-tools" -maxdepth 1 -mindepth 1 -type d | sort -V | tail -n1)
AAPT2="$BUILD_TOOLS/aapt2"
APKSIGNER="$BUILD_TOOLS/apksigner"

echo "=== APK Info ($APK) ==="
ls -lh "$APK"
"$AAPT2" dump badging "$APK" | grep -E '^(package:|sdkVersion:|targetSdkVersion:|native-code:)' || true

echo "=== Signature Verification ==="
"$APKSIGNER" verify --verbose --print-certs "$APK"
