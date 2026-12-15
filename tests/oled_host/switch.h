// A pretend console for tests/test_oled_app.py: just enough libnx to run oled/main.cpp on a PC.
// One profile: $PLAYER with its save slot in $SLOT. Several: $ACCOUNTS ("Anna=1:2,Ben=3:4", nickname=account id)
// with a slot per account in $SLOTS/<account id as 32 hex digits>. The mounted copy is in "save:", the SD card
// in "sdmc:".
// Like the real one, a commit fails when it touches more 16 KiB blocks than the journal holds,
// and whatever was not committed is gone after unmounting.
#pragma once
#include <dirent.h>
#include <unistd.h>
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
using s32 = int32_t; using s64 = int64_t; using Result = u32;
#define R_SUCCEEDED(rc) ((rc) == 0)
#define R_FAILED(rc) ((rc) != 0)
#define R_MODULE(rc) ((rc) & 0x1FF)
#define R_DESCRIPTION(rc) (((rc) >> 9) & 0x1FFF)
#define MAKERESULT(module, description) ((module) | ((description) << 9))

namespace host {
namespace fs = std::filesystem;
inline std::string env(const char* name, const char* fallback = "") {
    const char* value = getenv(name);
    return value ? value : fallback;
}
inline std::string read(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), {}};
}
struct Account { std::string name; u64 id[2]; };
inline std::vector<Account> accounts() {
    std::string list = env("ACCOUNTS");
    if (list.empty()) return {{env("PLAYER"), {1, 2}}};
    std::vector<Account> out;
    for (size_t at = 0; at < list.size();) {
        size_t end = list.find(',', at);
        if (end == std::string::npos) end = list.size();
        std::string item = list.substr(at, end - at);
        size_t eq = item.find('='), colon = item.find(':');
        out.push_back({item.substr(0, eq), {std::stoull(item.substr(eq + 1, colon - eq - 1)), std::stoull(item.substr(colon + 1))}});
        at = end + 1;
    }
    return out;
}
inline std::string slot(const u64 id[2]) {
    if (env("SLOTS").empty()) return env("SLOT");
    char hex[40];
    snprintf(hex, sizeof(hex), "%016llx%016llx", (unsigned long long)id[0], (unsigned long long)id[1]);
    return (fs::path(env("SLOTS")) / hex).string();
}
inline std::string mounted;  // the slot behind "save:"
inline size_t touched() {
    const size_t block = 0x4000;
    const fs::path slot = mounted;
    size_t blocks = 0;
    bool entries = false;
    for (const auto& e : fs::recursive_directory_iterator("save:")) {
        fs::path old = slot / fs::relative(e.path(), "save:");
        if (!fs::exists(old)) entries = true;
        if (!e.is_regular_file()) continue;
        std::string now = read(e.path()), was = fs::exists(old) ? read(old) : "";
        if (now.size() != was.size()) entries = true;
        for (size_t at = 0; at < now.size(); at += block)
            blocks += at >= was.size() || now.compare(at, block, was, at, block) != 0;
    }
    return blocks + (entries ? 2 : 0);
}
inline bool openFile() {
    const std::string mounted = fs::canonical("save:").string() + "/";
    for (const auto& e : fs::directory_iterator("/proc/self/fd")) {
        std::error_code error;
        auto target = fs::read_symlink(e.path(), error);
        if (!error && target.string().starts_with(mounted)) return true;
    }
    return false;
}
inline int commits = 0;
}  // namespace host

// --- accounts
struct AccountUid { u64 uid[2]; };
struct AccountProfile { AccountUid uid; };
struct AccountProfileBase { AccountUid uid; u64 lastEditTimestamp; char nickname[0x20]; };
constexpr int ACC_USER_LIST_SIZE = 8;
enum { AccountServiceType_Administrator };
inline Result accountInitialize(int) { return 0; }
inline void accountExit() {}
inline Result accountListAllUsers(AccountUid* out, s32 max, s32* count) {
    *count = 0;
    for (const auto& a : host::accounts())
        if (*count < max) out[(*count)++] = {{a.id[0], a.id[1]}};
    return 0;
}
inline Result accountGetProfile(AccountProfile* profile, AccountUid uid) { profile->uid = uid; return 0; }
inline Result accountProfileGet(AccountProfile* profile, void*, AccountProfileBase* base) {
    for (const auto& a : host::accounts())
        if (a.id[0] == profile->uid.uid[0] && a.id[1] == profile->uid.uid[1])
            snprintf(base->nickname, sizeof(base->nickname), "%s", a.name.c_str());
    return 0;
}
inline void accountProfileClose(AccountProfile*) {}

// --- games
struct NacpStruct { u64 user_account_save_data_size, user_account_save_data_journal_size, save_data_owner_id; };
struct NsApplicationControlData { NacpStruct nacp; u8 icon[16]; };
struct NsApplicationRecord { u64 application_id; };
enum { NsApplicationControlSource_Storage };
inline Result nsInitialize() { return 0; }
inline void nsExit() {}
inline Result nsIsAnyApplicationRunning(bool* out) { *out = false; return 0; }
inline Result nsListApplicationRecord(NsApplicationRecord* out, s32, s32 offset, s32* count) {
    *count = offset ? 0 : 1;
    if (!offset) out[0].application_id = std::stoull(host::env("TITLE"), nullptr, 16);
    return 0;
}
inline Result nsGetApplicationControlData(int, u64, NsApplicationControlData* out, size_t, size_t* size) {
    out->nacp = {64 << 20, std::stoull(host::env("JOURNAL")), 0};
    *size = sizeof(*out);
    return 0;
}

// --- save data
struct FsSaveDataAttribute { u64 application_id; AccountUid uid; u8 save_data_type; };
struct FsSaveDataCreationInfo { s64 save_data_size, journal_size; u64 available_size, owner_id; u8 save_data_space_id; };
struct FsSaveDataMetaInfo {};
enum { FsSaveDataType_Account, FsSaveDataSpaceId_User };
inline Result fsCreateSaveDataFileSystem(const FsSaveDataAttribute* attr, const FsSaveDataCreationInfo*, const FsSaveDataMetaInfo*) {
    return host::fs::create_directories(host::slot(attr->uid.uid)) ? 0 : MAKERESULT(2, 2);
}
inline Result fsdevMountSaveData(const char*, u64, AccountUid uid) {
    host::mounted = host::slot(uid.uid);
    if (!host::fs::exists(host::mounted)) return MAKERESULT(2, 1002);
    host::fs::remove_all("save:");
    host::fs::copy(host::mounted, "save:", host::fs::copy_options::recursive);
    return 0;
}
inline int fsdevUnmountDevice(const char*) { host::fs::remove_all("save:"); return 0; }
inline Result fsdevCommitDevice(const char*) {
    if (host::openFile()) return MAKERESULT(2, 6457);
    if (host::touched() * 0x4000 > std::stoull(host::env("JOURNAL"))) return MAKERESULT(2, 4301);
    host::fs::remove_all(host::mounted);
    host::fs::copy("save:", host::mounted, host::fs::copy_options::recursive);
    // Power cut right after this commit.
    if (++host::commits == std::stoi(host::env("CUT_AFTER", "0"))) _exit(9);
    return 0;
}

// --- screen, buttons, network
struct PadState {};
enum { HidNpadStyleSet_NpadStandard, HidNpadButton_Plus = 1, NifmServiceType_User = 0 };
inline void consoleInit(void*) {}
inline void consoleUpdate(void*) {}
inline void consoleExit(void*) {}
inline void padConfigureInput(int, int) {}
inline void padInitializeDefault(PadState*) {}
inline void padUpdate(PadState*) {}
inline u64 padGetButtonsDown(PadState*) { return HidNpadButton_Plus; }
inline bool appletMainLoop() { return true; }
inline Result nifmInitialize(int) { return 0; }
inline void nifmExit() {}
inline Result nifmGetCurrentIpAddress(u32* out) { *out = 0x0100007F; return 0; }
inline Result socketInitializeDefault() { return 0; }
inline void socketExit() {}

// --- crypto
inline void sha256CalculateHash(void* out, const void* data, size_t size) {
    static const u32 k[64] = {
        0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,
        0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,
        0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,
        0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,
        0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,
        0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
    u32 h[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    std::string m(static_cast<const char*>(data), size);
    m += char(0x80);
    while (m.size() % 64 != 56) m += char(0);
    for (int i = 7; i >= 0; i--) m += char(u64(size) * 8 >> (i * 8));
    auto r = [](u32 x, int n) { return x >> n | x << (32 - n); };
    for (size_t o = 0; o < m.size(); o += 64) {
        u32 w[64], v[8];
        for (int i = 0; i < 16; i++)
            w[i] = u32(u8(m[o+i*4])) << 24 | u32(u8(m[o+i*4+1])) << 16 | u32(u8(m[o+i*4+2])) << 8 | u8(m[o+i*4+3]);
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
    for (int i = 0; i < 32; i++) static_cast<u8*>(out)[i] = u8(h[i/4] >> (24 - i % 4 * 8));
}
