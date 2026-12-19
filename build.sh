#!/usr/bin/env bash
set -euo pipefail

BUILD_DATE="$(date +%F)"
mkdir -p releases

docker buildx build --platform linux/amd64 --load -t "agent-starter:${BUILD_DATE}" ./agent-starter
docker save -o "releases/agent-starter-linux-amd64-${BUILD_DATE}.tar" "agent-starter:${BUILD_DATE}"

docker buildx build --platform linux/amd64 --load -t "bookview:${BUILD_DATE}" ./bookview
docker save -o "releases/bookview-linux-amd64-${BUILD_DATE}.tar" "bookview:${BUILD_DATE}"

docker buildx build --platform linux/amd64 --load -t "baoview:${BUILD_DATE}" ./ff
docker save -o "releases/baoview-linux-amd64-${BUILD_DATE}.tar" "baoview:${BUILD_DATE}"
