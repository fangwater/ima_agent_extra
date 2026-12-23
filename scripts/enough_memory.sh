#!/bin/sh
# Exit 0 when at least $1 GiB of memory is available on this shared machine.
awk -v need="$1" '/^MemAvailable:/{found=1; ok=($2 >= need*1048576)} END{exit !(found && ok)}' /proc/meminfo
