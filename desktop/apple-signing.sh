#!/usr/bin/env bash
# Run only on a disposable macOS release runner. Never pass the secrets on to npm.
set -euo pipefail
chain="$RUNNER_TEMP/advisor.keychain-db"
case "$1" in
  import)
    if [[ -z $P12 || -z $P12_PASSWORD || -z $APPLE_ID || -z $APPLE_PASSWORD || -z $TEAM ]]; then
      echo "Ad hoc preview only"
      exit 0
    fi
    key=$(openssl rand -hex 32)
    security create-keychain -p "$key" "$chain"
    security set-keychain-settings -lut 7200 "$chain"
    security unlock-keychain -p "$key" "$chain"
    security list-keychains -d user -s "$chain" "$HOME/Library/Keychains/login.keychain-db"
    file="$RUNNER_TEMP/identity.p12"
    trap 'rm -f "$file"' EXIT
    printf '%s' "$P12" | base64 -D > "$file"
    security import "$file" -k "$chain" -P "$P12_PASSWORD" -T /usr/bin/codesign
    security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$key" "$chain" >/dev/null
    identity=$(security find-identity -v -p codesigning "$chain" | awk -v team="($TEAM)" '/"Developer ID Application: / && index($0, team) {print $2}')
    [[ $identity =~ ^[A-F0-9]{40}$ ]]
    xcrun notarytool store-credentials Advisor --keychain "$chain" --apple-id "$APPLE_ID" --password "$APPLE_PASSWORD" --team-id "$TEAM"
    echo "identity=$identity" >> "$GITHUB_OUTPUT"
    ;;
  notarize)
    submit() {
      xcrun notarytool submit "$1" --keychain "$chain" --keychain-profile Advisor --wait --output-format json |
        jq -e '.status == "Accepted"'
    }
    # A tarball cannot carry a stapled ticket. Apple indexes its signed binaries by hash.
    parts=$(mktemp -d)
    for part in runtime-assets/*.tar.gz; do
      target="$parts/$(basename "$part" .tar.gz)"
      mkdir "$target"
      tar -xzf "$part" -C "$target"
    done
    ditto -c -k "$parts" "$RUNNER_TEMP/components.zip"
    submit "$RUNNER_TEMP/components.zip"
    image=(dist/QuantPixie-Advisor-mac-*.dmg)
    [[ ${#image[@]} == 1 ]]
    codesign --force --sign "$QP_IDENTITY" --timestamp "${image[0]}"
    submit "${image[0]}"
    xcrun stapler staple "${image[0]}"
    xcrun stapler validate "${image[0]}"
    codesign --verify --strict "${image[0]}"
    spctl --assess --type open --context context:primary-signature "${image[0]}"
    ;;
  cleanup)
    if [[ -f $chain ]]; then security delete-keychain "$chain"; fi
    ;;
  *) exit 2 ;;
esac
