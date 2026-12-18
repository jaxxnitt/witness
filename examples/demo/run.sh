#!/bin/sh
# From a clone, without installing: the same demo as `witness-review demo`.
HERE=$(cd "$(dirname "$0")" && pwd)
exec "$HERE/../../tools/witness-review" demo
