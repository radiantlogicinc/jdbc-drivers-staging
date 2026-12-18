#!/usr/bin/env bash
# Writes the files that get published into a checkout of jdbc-drivers, and signs the manifest.
# Usage: publish.sh JDBC_DRIVERS_CHECKOUT SIGNING_KEY_FILE
#
# Only the files named here are published, so nothing else in this repository can leak.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
target="$1" key="$2" public="$root/keys/jdbc-drivers-signing.pub.pem"

if ! openssl pkey -in "$key" -pubout | cmp -s - "$public"; then
  echo "The signing key does not match keys/jdbc-drivers-signing.pub.pem." >&2
  exit 1
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
openssl pkeyutl -sign -inkey "$key" -rawin -in "$root/manifest.yaml" -out "$work/sig"
openssl pkeyutl -verify -pubin -inkey "$public" -rawin -in "$root/manifest.yaml" -sigfile "$work/sig"

cp "$root/manifest.yaml" "$target/manifest.yaml"
openssl base64 -A -in "$work/sig" -out "$target/manifest.yaml.sig"
cp "$public" "$target/jdbc-drivers-signing.pub.pem"
cp "$root/public/readme.md" "$target/readme.md"
cp "$root/LICENSE" "$target/LICENSE"
