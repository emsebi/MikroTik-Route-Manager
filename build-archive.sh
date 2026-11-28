#!/bin/sh
# Usage: ./build-archive.sh linux/arm64 | linux/amd64
set -eu
platform="${1:?Usage: ./build-archive.sh linux/arm64 or linux/amd64}"
case "$platform" in
    linux/arm64) arch=arm64 ;;
    linux/amd64) arch=amd64 ;;
    *) echo 'Supported by this script: linux/arm64, linux/amd64' >&2; exit 2 ;;
esac
tag="mikrotik-route-manager:0.2-${arch}"
docker buildx build --platform "$platform" --tag "$tag" --load .
docker save --output "mikrotik-route-manager-0.2-${arch}.tar" "$tag"
echo "Image archive: mikrotik-route-manager-0.2-${arch}.tar"
