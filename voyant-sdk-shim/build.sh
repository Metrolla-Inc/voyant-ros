#!/bin/sh
# Build Metrolla's four voyant-api C++ wrapper libraries (voyant-sdk-shim/README.md).
#
#   voyant-sdk-shim/build.sh INCLUDE_ROOT OUT_DIR
#
# INCLUDE_ROOT is the directory holding voyant_api/ (normally /usr/include, where the
# voyant-api-dev package installs the headers). OUT_DIR receives libcarbon_config.a,
# libcarbon_client_cpp.a, libvoyant_playback.a and libvoyant_data_recorder.a, the names and
# contents the package's CMake config (voyant-api-config.cmake) links.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
inc=${1:?usage: build.sh INCLUDE_ROOT OUT_DIR}
out=${2:?usage: build.sh INCLUDE_ROOT OUT_DIR}
CXX=${CXX:-g++}
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
flags="-std=c++17 -O2 -fPIC -Wall -Wextra -Werror -I$inc/voyant_api -I$inc/voyant_api/cbindings"
for lib in carbon_config carbon_client_cpp voyant_playback voyant_data_recorder; do
    case $lib in
        carbon_client_cpp) src=carbon_client ;;
        *) src=$lib ;;
    esac
    # shellcheck disable=SC2086  # flags is a list of words on purpose
    $CXX $flags -c "$here/src/$src.cpp" -o "$work/$src.cpp.o"
    rm -f "$out/lib$lib.a"
    ar rcs "$out/lib$lib.a" "$work/$src.cpp.o"
done
ls -l "$out"/lib*.a
