// A pretend console for tests/test_oled_sysmodule.py: just enough libnx to run oled/sysmodule/main.cpp on a PC.
// Networking is real (BSD sockets against the test server). Time is virtual: svcSleepThread advances it.
//
// Save slots live in $SAVES/<OLED account id>/<title id>/. There is deliberately no way to write one:
// fsdevMountSaveData, fsdevCommitDevice and fsCreateSaveDataFileSystem do not exist here, so a service that
// called them would not even compile. A read-only mount is a copy that must be unchanged when unmounted.
//
// Environment:
//   ACCOUNTS  "Anna=1:2,Ben=3:4"  nickname=uid[0]:uid[1]
//   GAME      "100-400,900-1000"     seconds of virtual time during which a game runs
//   ALBUM     same, for the album applet (homebrew)
//   PLAY      "250:/path/to/dir"     at that time, copy dir over the current folder, the pretend console
//                                    (progress made while playing, or a config.ini edited on the console)
//   NO_NETWORK set: no IP address
//   UNTIL     stop the process once this much virtual time has passed
#pragma once
#include <unistd.h>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

using u8 = uint8_t; using u16 = uint16_t; using u32 = uint32_t; using u64 = uint64_t;
using s32 = int32_t; using s64 = int64_t; using Result = u32; using Handle = u32;
#define R_SUCCEEDED(rc) ((rc) == 0)
#define R_FAILED(rc) ((rc) != 0)
#define R_MODULE(rc) ((rc) & 0x1FF)
#define R_DESCRIPTION(rc) (((rc) >> 9) & 0x1FFF)
#define MAKERESULT(module, description) ((module) | ((description) << 9))
#define INVALID_HANDLE ((Handle)0)
#define CUR_PROCESS_HANDLE ((Handle)0xFFFF8001)

namespace host {
namespace fs = std::filesystem;
inline std::string env(const char* name, const char* fallback = "") {
    const char* value = getenv(name);
    return value ? value : fallback;
}
inline u64 now = 0;  // virtual nanoseconds
inline bool within(const char* name) {
    std::string spec = env(name);
    for (size_t at = 0; at < spec.size();) {
        size_t end = spec.find(',', at);
        if (end == std::string::npos) end = spec.size();
        std::string window = spec.substr(at, end - at);
        size_t dash = window.find('-');
        u64 from = std::stoull(window.substr(0, dash)) * 1000000000ULL, to = std::stoull(window.substr(dash + 1)) * 1000000000ULL;
        if (now >= from && now < to) return true;
        at = end + 1;
    }
    return false;
}
inline bool played = false;
inline void advance(u64 ns) {
    now += ns;
    std::string play = env("PLAY");
    if (!played && !play.empty() && now >= std::stoull(play.substr(0, play.find(':'))) * 1000000000ULL) {
        played = true;
        fs::copy(play.substr(play.find(':') + 1), ".", fs::copy_options::recursive | fs::copy_options::overwrite_existing);
    }
    std::string until = env("UNTIL");
    if (!until.empty() && now >= std::stoull(until) * 1000000000ULL) exit(0);
}
inline std::string tree(const fs::path& root) {
    std::string out;
    std::vector<fs::path> paths;
    for (const auto& e : fs::recursive_directory_iterator(root)) paths.push_back(e.path());
    std::sort(paths.begin(), paths.end());
    for (const auto& p : paths) {
        out += fs::relative(p, root).string() + "\n";
        if (fs::is_regular_file(p)) {
            std::ifstream in(p, std::ios::binary);
            out += std::string(std::istreambuf_iterator<char>(in), {}) + "\n";
        }
    }
    return out;
}
inline std::string mountedFrom;
inline void fail(const char* why, int code) {
    fprintf(stderr, "pretend console: %s\n", why);
    _exit(code);
}
}  // namespace host

// --- kernel
enum { InfoType_TotalMemorySize = 6, InfoType_UsedMemorySize = 7, InfoType_ResourceLimit = 9 };
enum LimitableResource { LimitableResource_Memory };
inline Result svcGetSystemInfo(u64*, u64, Handle, u64) { return MAKERESULT(1, 1); }
inline Result svcGetInfo(u64*, u32, Handle, u64) { return MAKERESULT(1, 1); }
inline Result svcGetResourceLimitLimitValue(s64*, Handle, LimitableResource) { return MAKERESULT(1, 1); }
inline Result svcGetResourceLimitCurrentValue(s64*, Handle, LimitableResource) { return MAKERESULT(1, 1); }
inline Result svcCloseHandle(Handle) { return 0; }
inline void svcSleepThread(s64 ns) { host::advance(u64(ns)); }
inline u64 armGetSystemTick() { return host::now; }
inline u64 armGetSystemTickFreq() { return 1000000000ULL; }

// --- accounts
struct AccountUid { u64 uid[2]; };
struct AccountProfile { AccountUid uid; };
struct AccountProfileBase { AccountUid uid; u64 lastEditTimestamp; char nickname[0x20]; };
constexpr int ACC_USER_LIST_SIZE = 8;
enum { AccountServiceType_System };
namespace host {
struct User { std::string name; AccountUid uid; };
inline std::vector<User> users() {
    std::vector<User> out;
    std::string spec = env("ACCOUNTS");
    for (size_t at = 0; at < spec.size();) {
        size_t end = spec.find(',', at);
        if (end == std::string::npos) end = spec.size();
        std::string item = spec.substr(at, end - at);
        size_t eq = item.find('='), colon = item.find(':');
        out.push_back({item.substr(0, eq), {{std::stoull(item.substr(eq + 1, colon - eq - 1)), std::stoull(item.substr(colon + 1))}}});
        at = end + 1;
    }
    return out;
}
}  // namespace host
inline Result accountInitialize(int) { return 0; }
inline void accountExit() {}
inline Result accountListAllUsers(AccountUid* out, s32 max, s32* count) {
    auto all = host::users();
    *count = 0;
    for (const auto& u : all) if (*count < max) out[(*count)++] = u.uid;
    return 0;
}
inline Result accountGetProfile(AccountProfile* profile, AccountUid uid) { profile->uid = uid; return 0; }
inline Result accountProfileGet(AccountProfile* profile, void*, AccountProfileBase* base) {
    for (const auto& u : host::users())
        if (u.uid.uid[0] == profile->uid.uid[0] && u.uid.uid[1] == profile->uid.uid[1])
            snprintf(base->nickname, sizeof(base->nickname), "%s", u.name.c_str());
    return 0;
}
inline void accountProfileClose(AccountProfile*) {}

// --- process manager: is a game or the album running?
inline Result pmdmntInitialize() { return 0; }
inline void pmdmntExit() {}
inline Result pmdmntGetApplicationProcessId(u64* pid) {
    if (!host::within("GAME")) return MAKERESULT(15, 1);
    *pid = 0x80;
    return 0;
}
inline Result pmdmntGetProcessId(u64* pid, u64 program) {
    if (program != 0x010000000000100DULL || !host::within("ALBUM")) return MAKERESULT(15, 1);
    *pid = 0x81;
    return 0;
}

// --- network
enum { NifmServiceType_User };
enum BsdServiceType { BsdServiceType_User = 1 };
struct SocketInitConfig {
    u32 tcp_tx_buf_size, tcp_rx_buf_size, tcp_tx_buf_max_size, tcp_rx_buf_max_size, udp_tx_buf_size, udp_rx_buf_size;
    u32 sb_efficiency, num_bsd_sessions;
    BsdServiceType bsd_service_type;
};
inline Result socketInitialize(const SocketInitConfig*) { return 0; }
inline void socketExit() {}
inline Result nifmInitialize(int) { return 0; }
inline void nifmExit() {}
inline Result nifmGetCurrentIpAddress(u32* ip) {
    *ip = host::env("NO_NETWORK").empty() ? 0x0100007F : 0;
    return 0;
}

// --- save data, read only
inline Result fsdevMountSaveDataReadOnly(const char* name, u64 application, AccountUid uid) {
    if (host::within("GAME") || host::within("ALBUM")) host::fail("a save was mounted while a game or the album ran", 13);
    char id[64];
    snprintf(id, sizeof(id), "%016llx%016llx/%016llx", (unsigned long long)uid.uid[0], (unsigned long long)uid.uid[1],
             (unsigned long long)application);
    host::fs::path source = host::fs::path(host::env("SAVES")) / id;
    if (!host::fs::exists(source)) return MAKERESULT(2, 1002);
    std::string device = std::string(name) + ":";
    host::fs::remove_all(device);
    host::fs::copy(source, device, host::fs::copy_options::recursive);
    host::mountedFrom = source;
    std::ofstream("mounts.log", std::ios::app) << id << "\n";
    return 0;
}
// Every folder $SAVES/<account>/<title> is an account save. A file $SAVES/<account>/<title>.device stands for a
// save of another kind, which the service must leave out.
enum { FsSaveDataSpaceId_User = 1 };
enum { FsSaveDataType_System = 0, FsSaveDataType_Account = 1, FsSaveDataType_Device = 3 };
struct FsSaveDataInfo {
    u64 save_data_id; u8 save_data_space_id, save_data_type, pad[6]; AccountUid uid; u64 system_save_data_id,
    application_id, size;
};
struct FsSaveDataInfoReader { std::vector<FsSaveDataInfo> entries; size_t at = 0; };
inline Result fsOpenSaveDataInfoReader(FsSaveDataInfoReader* out, int space) {
    if (space != FsSaveDataSpaceId_User) return MAKERESULT(2, 1);
    out->entries.clear();
    out->at = 0;
    const host::fs::path root = host::env("SAVES");
    if (!host::fs::exists(root)) return 0;
    for (const auto& account : host::fs::directory_iterator(root)) {
        const std::string id = account.path().filename().string();
        if (id.size() != 32) continue;
        for (const auto& save : host::fs::directory_iterator(account.path())) {
            std::string title = save.path().stem().string();
            FsSaveDataInfo info{};
            info.save_data_type = save.is_directory() ? FsSaveDataType_Account : FsSaveDataType_Device;
            info.uid = {{std::stoull(id.substr(0, 16), nullptr, 16), std::stoull(id.substr(16), nullptr, 16)}};
            info.application_id = std::stoull(title, nullptr, 16);
            out->entries.push_back(info);
        }
    }
    return 0;
}
inline Result fsSaveDataInfoReaderRead(FsSaveDataInfoReader* r, FsSaveDataInfo* buf, size_t max, s64* total) {
    size_t n = std::min(max, r->entries.size() - r->at);
    std::copy_n(r->entries.begin() + long(r->at), n, buf);
    r->at += n;
    *total = s64(n);
    return 0;
}
inline void fsSaveDataInfoReaderClose(FsSaveDataInfoReader*) {}
inline int fsdevUnmountDevice(const char* name) {
    std::string device = std::string(name) + ":";
    if (host::tree(device) != host::tree(host::mountedFrom)) host::fail("a read-only save was changed", 14);
    host::fs::remove_all(device);
    return 0;
}

// --- crypto
struct Sha256Context { u32 h[8]; u8 block[64]; size_t used; u64 bits; };
inline void sha256Block(u32* h, const u8* p) {
    static const u32 k[64] = {
        0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,
        0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,
        0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,
        0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,
        0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,
        0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
    auto r = [](u32 x, int n) { return x >> n | x << (32 - n); };
    u32 w[64], v[8];
    for (int i = 0; i < 16; i++) w[i] = u32(p[i*4]) << 24 | u32(p[i*4+1]) << 16 | u32(p[i*4+2]) << 8 | p[i*4+3];
    for (int i = 16; i < 64; i++)
        w[i] = w[i-16] + (r(w[i-15],7) ^ r(w[i-15],18) ^ w[i-15] >> 3) + w[i-7] + (r(w[i-2],17) ^ r(w[i-2],19) ^ w[i-2] >> 10);
    memcpy(v, h, sizeof(v));
    for (int i = 0; i < 64; i++) {
        u32 a = v[7] + (r(v[4],6) ^ r(v[4],11) ^ r(v[4],25)) + ((v[4] & v[5]) ^ (~v[4] & v[6])) + k[i] + w[i];
        u32 b = (r(v[0],2) ^ r(v[0],13) ^ r(v[0],22)) + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
        for (int j = 7; j > 0; j--) v[j] = v[j-1];
        v[4] += a; v[0] = a + b;
    }
    for (int i = 0; i < 8; i++) h[i] += v[i];
}
inline void sha256ContextCreate(Sha256Context* c) {
    static const u32 start[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    memcpy(c->h, start, sizeof(start));
    c->used = 0;
    c->bits = 0;
}
inline void sha256ContextUpdate(Sha256Context* c, const void* src, size_t size) {
    auto p = static_cast<const u8*>(src);
    c->bits += u64(size) * 8;
    while (size--) {
        c->block[c->used++] = *p++;
        if (c->used == 64) { sha256Block(c->h, c->block); c->used = 0; }
    }
}
inline void sha256ContextGetHash(Sha256Context* c, void* dst) {
    u64 bits = c->bits;
    u8 pad = 0x80, zero = 0;
    sha256ContextUpdate(c, &pad, 1);
    while (c->used != 56) sha256ContextUpdate(c, &zero, 1);
    for (int i = 7; i >= 0; i--) { u8 b = u8(bits >> (i * 8)); sha256ContextUpdate(c, &b, 1); }
    for (int i = 0; i < 32; i++) static_cast<u8*>(dst)[i] = u8(c->h[i/4] >> (24 - i % 4 * 8));
}
