#!/bin/bash
# Baut den Savekeeper-Dienst (Atmosphere-Sysmodul) und legt ihn so ab, wie er auf die SD-Karte gehoert.
set -eu
export PATH="$DEVKITPRO/devkitA64/bin:$DEVKITPRO/tools/bin:$PATH"
id=4200534156454B50
rm -rf out
mkdir -p out/exefs
# Ohne Ausnahmen und RTTI: kleiner, und im Hintergrund faengt ohnehin niemand eine Ausnahme.
# gnu++20 wie die uNSS-Vorlage: newlib zeigt sonst POSIX-Namen wie strnlen oder getaddrinfo nicht.
aarch64-none-elf-g++ -std=gnu++20 -O2 -Wall -Wextra -Werror -fPIE -ffunction-sections -fdata-sections \
  -fno-exceptions -fno-rtti -march=armv8-a+crc+crypto -mtune=cortex-a57 -mtp=soft -D__SWITCH__ \
  -isystem "$DEVKITPRO/libnx/include" -specs="$DEVKITPRO/libnx/switch.specs" \
  main.cpp -o out/savekeeper-sync.elf -L"$DEVKITPRO/libnx/lib" -lnx
elf2nso out/savekeeper-sync.elf out/exefs/main
npdmtool sysmodule.json out/exefs/main.npdm
build_pfs0 out/exefs out/exefs.nsp
# Zum Kopieren auf die SD-Karte. Die Konfiguration liegt nur als Beispiel bei, damit sie keine eigene ueberschreibt.
sd=out/sd
mkdir -p "$sd/atmosphere/contents/$id/flags" "$sd/switch/Savekeeper/sysmodule"
cp out/exefs.nsp "$sd/atmosphere/contents/$id/exefs.nsp"
: > "$sd/atmosphere/contents/$id/flags/boot2.flag"
cp config.example.ini "$sd/switch/Savekeeper/sysmodule/config.example.ini"
ls -l out/exefs.nsp
