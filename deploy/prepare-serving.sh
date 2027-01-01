#!/bin/sh
set -eu
guard=$(dirname "$0")/grid-storage-check
guard=$(realpath "$guard")
cd /srv/grid
sh "$guard" --cwd
test ! -L serving
if [ -e serving ]; then
    test -d serving
    ! mountpoint -q serving || exit 1
fi
install -d -o 10001 -g 10001 -m 0755 serving
