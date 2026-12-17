#!/bin/bash
# Starts the built application on an X11 screen, in a container that has
# none of the libraries of the machine it was built on:
#
#   docker run --rm -v "$PWD:/repo:ro" ubuntu:24.04 \
#       /repo/packaging/linux/check_x11_start.sh /repo/dist/pytodo-qt
#
# It fails when a library the application needs was not packed, and when the
# build needs a newer glibc than the container's. Only what every desktop has
# is installed here: an X server and OpenGL.

set -eu

APP_DIR="$1"
LOG=/tmp/pytodo-qt.log

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends xvfb libgl1 libegl1 > /dev/null

Xvfb :99 > /dev/null 2>&1 &
export DISPLAY=:99 QT_QPA_PLATFORM=xcb LANG=C.UTF-8

"${APP_DIR}/pytodo-qt" > "${LOG}" 2>&1 &
APP=$!

for _ in $(seq 60); do
    sleep 1
    if ! kill -0 "${APP}" 2> /dev/null; then
        break
    fi
    if grep -q "Main window created" "${LOG}"; then
        # Up, and not about to fall over
        sleep 3
        if kill -0 "${APP}" 2> /dev/null; then
            echo "X11 start OK"
            exit 0
        fi
        break
    fi
done

echo "The application did not start on X11:" >&2
tail -n 40 "${LOG}" >&2
exit 1
