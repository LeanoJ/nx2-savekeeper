#!/bin/bash
set -eu
export PATH="$DEVKITPRO/devkitA64/bin:$DEVKITPRO/tools/bin:$DEVKITPRO/portlibs/switch/bin:$PATH"
mkdir -p out
aarch64-none-elf-g++ -std=c++20 -O2 -Wall -Wextra -Werror -fPIE -ffunction-sections -fdata-sections \
  -march=armv8-a+crc+crypto -mtune=cortex-a57 -mtp=soft -D__SWITCH__ \
  -isystem "$DEVKITPRO/libnx/include" -isystem "$DEVKITPRO/portlibs/switch/include" \
  -specs="$DEVKITPRO/libnx/switch.specs" main.cpp -o out/Savekeeper.elf \
  -L"$DEVKITPRO/libnx/lib" $(curl-config --libs) -lnx
nacptool --create "Savekeeper OLED" "NX2 Savekeeper" "0.3.3" out/Savekeeper.nacp
elf2nro out/Savekeeper.elf out/Savekeeper.nro --icon="$DEVKITPRO/libnx/default_icon.jpg" --nacp=out/Savekeeper.nacp
