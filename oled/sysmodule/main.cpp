// Savekeeper-Dienst fuer die OLED, Stufe 1: laedt geaenderte Kontospielstaende hoch und schreibt nie einen.
//
// Ein Atmosphere-Sysmodul, das mit der Konsole startet. Nach jedem beendeten Spiel und sonst in einem festen
// Intervall liest es die Spielstaende der konfigurierten Profile, vergleicht sie mit dem zuletzt gemeldeten
// Stand und schickt Aenderungen im Modus "nur hochladen" an den Keeper-Endpunkt von Savekeeper.
// Spielstaende haengt es nur lesend ein. Einen Switch-2-Stand nimmt es nie an: das bleibt Sache der App.
//
// Absturzsicherung, Backoff, Ressourcenprotokoll und das spaete Oeffnen der Dienste folgen dem uNSS-Sysmodul
// (github.com/prodeveloper0/uNSS, MIT-Lizenz, Copyright (c) 2025 Samuel Lee). Dort stehen die Begruendungen
// aus den Abstuerzen, die zu diesen Regeln gefuehrt haben.
#include <switch.h>
#include <dirent.h>
#include <fcntl.h>
#include <malloc.h>
#include <netdb.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>
#include <algorithm>
#include <cerrno>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <map>
#include <string>
#include <vector>

using namespace std;

#define VERSION "0.1.4"
#define OWN_ID "4200534156454B50"
#define HOME "sdmc:/switch/Savekeeper/"
#define FOLDER HOME "sysmodule/"
#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif

// Der malloc-Speicher ist ein festes Feld und geht beim Start ganz vom Systempool ab, ob er gebraucht wird
// oder nicht. Zu viel davon hat bei uNSS andere Systemmodule und damit den Start der Konsole umgebracht
// (6 MiB, mit sys-ftpd auch 2 MiB); 1 MiB lief dort mit curl, mbedTLS und ZIP. Dieser Dienst hat nichts
// davon und braucht die Haelfte. Reicht es doch nicht, scheitert ein Upload, nicht die Konsole.
constexpr size_t HEAP_SIZE = 0x80000;

const char* const CONFIG_PATH = FOLDER "config.ini";
const char* const LOG_PATH = FOLDER "log.txt";
const char* const LOG_OLD_PATH = FOLDER "log.old.txt";
const char* const STATE_PATH = FOLDER "state.txt";
const char* const STATE_TMP_PATH = FOLDER "state.tmp";
const char* const STAGE_PATH = FOLDER "upload.tmp";
const char* const RUN_MARKER_PATH = FOLDER ".running";
const char* const STRIKES_PATH = FOLDER ".crashes";
const char* const BOOT_FLAG = "sdmc:/atmosphere/contents/" OWN_ID "/flags/boot2.flag";
const char* const BOOT_FLAG_CRASHED = "sdmc:/atmosphere/contents/" OWN_ID "/flags/boot2.flag.crashed";
const char* const CRASH_REPORTS = "sdmc:/atmosphere/crash_reports";
const char* const FATAL_REPORTS = "sdmc:/atmosphere/fatal_reports";

constexpr long LOG_LIMIT = 256 << 10;
constexpr u64 STARTUP_GRACE = 30;  // Sekunden, bis die Systemmodule stehen. Frueher zugreifen hat HID umgebracht.
constexpr u64 POLL = 30;           // so oft wird nachgesehen, ob ein Spiel laeuft
constexpr u64 SETTLE = 10;         // nach Spielende kurz warten
constexpr u64 RETRY = 300;         // nach einem gescheiterten Durchlauf
constexpr int NETWORK_WAIT = 60;
constexpr int BACKOFF_MAX_MINUTES = 120;
constexpr u64 LIMIT = 16 << 20;  // wie die App: Paket mit Namen und Pruefsumme
constexpr size_t MAX_FILES = 1024;
constexpr size_t REPLY_LIMIT = 16 << 10;
constexpr int CONNECT_TIMEOUT_MS = 6000;
// So lange darf eine Verbindung ohne Fortschritt bleiben. Die Tests setzen es herunter.
#ifndef SK_IO_TIMEOUT_S
#define SK_IO_TIMEOUT_S 60
#endif
constexpr int IO_TIMEOUT_MS = SK_IO_TIMEOUT_S * 1000;
// Kleine Stuecke je send(): die Socketschicht hat nur wenig Speicher (siehe networkReady).
constexpr size_t SEND_CHUNK = 0x2000;
constexpr Result PROCESS_NOT_FOUND = MAKERESULT(15, 1);  // pm: kein solcher Prozess
constexpr u64 ALBUM = 0x010000000000100D;  // hier laufen Homebrew-Apps wie JKSV oder Savekeeper OLED
const char* const MOUNT = "skread";
const string ROOT = "skread:/";

static bool g_accounts = false, g_pm = false, g_sockets = false, g_nifm = false;
// Ein Puffer fuer alles, was gelesen und gesendet wird. Statisch, damit er nicht vom Heap abgeht.
static u8 g_buffer[0x8000];

static void closeServices() {
    if (g_nifm) nifmExit();
    if (g_sockets) socketExit();
    if (g_pm) pmdmntExit();
    if (g_accounts) accountExit();
    g_nifm = g_sockets = g_pm = g_accounts = false;
}

#ifdef __SWITCH__
extern "C" {
u32 __nx_applet_type = AppletType_None;
u32 __nx_fs_num_sessions = 1;
void __libnx_init_time(void);

void __libnx_initheap(void) {
    static u8 heap[HEAP_SIZE];
    extern void* fake_heap_start;
    extern void* fake_heap_end;
    fake_heap_start = heap;
    fake_heap_end = heap + sizeof(heap);
}

void __appInit(void) {
    if (R_FAILED(smInitialize())) diagAbortWithResult(MAKERESULT(Module_Libnx, LibnxError_InitFail_SM));
    if (R_SUCCEEDED(setsysInitialize())) {
        SetSysFirmwareVersion fw;
        if (R_SUCCEEDED(setsysGetFirmwareVersion(&fw))) hosversionSet(MAKEHOSVERSION(fw.major, fw.minor, fw.micro));
        setsysExit();
    }
    if (R_SUCCEEDED(timeInitialize())) __libnx_init_time();
    if (R_FAILED(fsInitialize())) diagAbortWithResult(MAKERESULT(Module_Libnx, LibnxError_InitFail_FS));
    fsdevMountSdmc();
    // Mehr nicht. Konten, pm und Netz erst nach der Schonfrist; SM bleibt offen, weil sie es dann brauchen.
}

void __appExit(void) {
    closeServices();
    fsdevUnmountAll();
    timeExit();
    fsExit();
}
}
#endif

// ---------------------------------------------------------------- Protokoll

static void logLine(const string& text) {
    struct stat st{};
    if (stat(LOG_PATH, &st) == 0 && st.st_size > LOG_LIMIT) {
        remove(LOG_OLD_PATH);
        rename(LOG_PATH, LOG_OLD_PATH);
    }
    FILE* file = fopen(LOG_PATH, "a");
    if (!file) return;
    time_t now = time(nullptr);
    char stamp[32] = "";
    if (struct tm* local = localtime(&now)) strftime(stamp, sizeof(stamp), "%Y-%m-%d %H:%M:%S ", local);
    // Jede Zeile wird sofort geschlossen: sie soll auch einen Absturz direkt danach ueberstehen.
    fprintf(file, "%s%s\n", stamp, text.c_str());
    fclose(file);
}

static void logFormat(const char* format, ...) __attribute__((format(printf, 1, 2)));
static void logFormat(const char* format, ...) {
    char text[640];
    va_list args;
    va_start(args, format);
    vsnprintf(text, sizeof(text), format, args);
    va_end(args);
    logLine(text);
}

static void logHeapUsage(const char* when) {
    const struct mallinfo info = mallinfo();
    logFormat("Heap %s: %d KB belegt, %d KB Spitze, %d KB gesamt", when, int(info.uordblks / 1024), int(info.arena / 1024),
         int(HEAP_SIZE / 1024));
}

// Wie frei die Pools sind und was dieser Prozess haelt. Bei Abstuerzen von Systemmodulen (2001-0132) zeigt das,
// welcher Topf leer war.
static void logResourceLimits(const char* when) {
    static const char* const POOLS[] = {"application", "applet", "system", "system-unsafe"};
    for (u64 pool = 0; pool < 4; pool++) {
        u64 total = 0, used = 0;
        if (R_FAILED(svcGetSystemInfo(&total, 0, INVALID_HANDLE, pool)) ||
            R_FAILED(svcGetSystemInfo(&used, 1, INVALID_HANDLE, pool))) {
            logFormat("Pool %s: nicht lesbar", POOLS[pool]);
            continue;
        }
        logFormat("Pool %s %s: %llu von %llu KB belegt", POOLS[pool], when, (unsigned long long)(used / 1024),
             (unsigned long long)(total / 1024));
    }
    u64 total = 0, used = 0;
    if (R_SUCCEEDED(svcGetInfo(&total, InfoType_TotalMemorySize, CUR_PROCESS_HANDLE, 0)) &&
        R_SUCCEEDED(svcGetInfo(&used, InfoType_UsedMemorySize, CUR_PROCESS_HANDLE, 0)))
        logFormat("Prozess %s: %llu von %llu KB", when, (unsigned long long)(used / 1024), (unsigned long long)(total / 1024));
    // Nur mit INVALID_HANDLE lesbar (der Kernel prueft das), siehe uNSS.
    u64 value = 0;
    if (R_FAILED(svcGetInfo(&value, InfoType_ResourceLimit, INVALID_HANDLE, 0))) {
        logLine("Ressourcenlimits nicht lesbar");
        return;
    }
    const Handle limits = Handle(value);
    static const char* const NAMES[] = {"Speicher-KB", "Threads", "Events", "Transferspeicher", "Sessions"};
    for (int which = 0; which < 5; which++) {
        s64 limit = 0, current = 0;
        if (R_FAILED(svcGetResourceLimitLimitValue(&limit, limits, LimitableResource(which))) ||
            R_FAILED(svcGetResourceLimitCurrentValue(&current, limits, LimitableResource(which)))) {
            logFormat("Limit %s: nicht lesbar", NAMES[which]);
            continue;
        }
        if (which == 0) limit /= 1024, current /= 1024;
        logFormat("Limit %s %s: %lld von %lld", NAMES[which], when, (long long)current, (long long)limit);
    }
    svcCloseHandle(limits);
}

static void logPoolsBrief(const char* when) {
    static const char* const SHORT[] = {"app", "applet", "sys", "sys-unsafe"};
    string line = string("Pools ") + when + " (KB frei):";
    for (u64 pool = 0; pool < 4; pool++) {
        u64 total = 0, used = 0;
        bool ok = R_SUCCEEDED(svcGetSystemInfo(&total, 0, INVALID_HANDLE, pool)) &&
                  R_SUCCEEDED(svcGetSystemInfo(&used, 1, INVALID_HANDLE, pool));
        line += string(" ") + SHORT[pool] + "=" + (ok ? to_string((total - used) / 1024) : "?");
    }
    logLine(line);
}

// ---------------------------------------------------------------- Absturzsicherung (aus uNSS)

static int countEntries(const char* folder, bool ownOnly) {
    DIR* dir = opendir(folder);
    if (!dir) return 0;
    int count = 0;
    while (struct dirent* entry = readdir(dir)) {
        if (entry->d_name[0] == '.') continue;
        string name = entry->d_name;
        for (char& c : name) c = char(tolower((unsigned char)c));
        // crash_reports tragen die Programm-ID des abgestuerzten Prozesses im Namen.
        if (!ownOnly || name.find("4200534156454b50") != string::npos) count++;
    }
    closedir(dir);
    return count;
}
static int countOwnCrashReports() { return countEntries(CRASH_REPORTS, true); }
// fatal_reports gehoeren zu Systemprozessen. Ob wir sie verursacht haben, laesst sich nicht unterscheiden.
static int countFatalReports() { return countEntries(FATAL_REPORTS, false); }

enum class Phase { Boot = 0, Round = 1 };

struct RunMarker {
    static void clear() { remove(RUN_MARKER_PATH); }
    static void write(Phase phase) {
        if (FILE* file = fopen(RUN_MARKER_PATH, "w")) {
            fprintf(file, "%d %d %d", countFatalReports(), int(phase), countOwnCrashReports());
            fclose(file);
        }
    }
    static bool read(int& fatal, Phase& phase, int& own) {
        FILE* file = fopen(RUN_MARKER_PATH, "r");
        if (!file) return false;
        int p = 0;
        own = -1;
        int fields = fscanf(file, "%d %d %d", &fatal, &p, &own);
        fclose(file);
        if (fields < 1) return false;
        phase = fields >= 2 && p == int(Phase::Round) ? Phase::Round : Phase::Boot;
        if (fields < 3) own = -1;
        return true;
    }
};

struct CrashStrikes {
    static int read() {
        int value = 0;
        if (FILE* file = fopen(STRIKES_PATH, "r")) {
            if (fscanf(file, "%d", &value) != 1) value = 0;
            fclose(file);
        }
        return max(value, 0);
    }
    static void write(int value) {
        if (FILE* file = fopen(STRIKES_PATH, "w")) {
            fprintf(file, "%d", value);
            fclose(file);
        }
    }
    static void reset() { remove(STRIKES_PATH); }
};

// 1 -> 5 Minuten, 2 -> 20, 3 -> 80, danach 120. Ein fremder Absturz waehrend eines Durchlaufs kostet so nur
// kurz, ein eigener Fehler, der sich wiederholt, steigt schnell nach oben.
static int backoffMinutes(int strikes) {
    int minutes = 5;
    for (int i = 1; i < strikes && minutes < BACKOFF_MAX_MINUTES; i++) minutes *= 4;
    return min(minutes, BACKOFF_MAX_MINUTES);
}

// Naechster Start ohne diesen Dienst. Wiedereinschalten: boot2.flag.crashed in boot2.flag umbenennen.
static void disableSelf() {
    remove(BOOT_FLAG_CRASHED);
    rename(BOOT_FLAG, BOOT_FLAG_CRASHED);
}

// ---------------------------------------------------------------- Konfiguration

struct Profile {
    string name, uid;  // Profilname auf der OLED, Benutzer-ID aus lfs-save auf der Switch 2
};

struct Config {
    bool active = false;
    string error;
    string host, base, password;
    int port = 80;
    int interval = 60;
    vector<Profile> profiles;
};

static string trim(const string& s) {
    size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == string::npos ? "" : s.substr(a, b - a + 1);
}

static string lower(string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}

static bool validHex(const string& s, size_t n) {
    return s.size() == n && s.find_first_not_of("0123456789abcdef") == string::npos;
}

static bool parseServer(const string& url, Config& c) {
    if (!url.starts_with("http://")) return false;
    string rest = url.substr(7);
    while (!rest.empty() && rest.back() == '/') rest.pop_back();
    size_t slash = rest.find('/');
    string hostPort = rest.substr(0, slash);
    c.base = slash == string::npos ? "" : rest.substr(slash);
    size_t colon = hostPort.find(':');
    c.host = hostPort.substr(0, colon);
    if (colon != string::npos) {
        string port = hostPort.substr(colon + 1);
        if (port.empty() || port.size() > 5 || port.find_first_not_of("0123456789") != string::npos) return false;
        c.port = atoi(port.c_str());
    }
    return !c.host.empty() && c.port > 0 && c.port < 65536 && c.host.find_first_of(" @?#") == string::npos &&
           c.base.find_first_of(" ?#") == string::npos;
}

static Config loadConfig() {
    Config c;
    FILE* file = fopen(CONFIG_PATH, "r");
    if (!file) {
        c.error = "Datei fehlt (Vorlage: config.example.ini)";
        return c;
    }
    char buffer[512];
    string server;
    bool sawActive = false;
    for (int number = 1; c.error.empty() && fgets(buffer, sizeof(buffer), file); number++) {
        string line = buffer;
        // Windows-Editoren schreiben gern BOM und CRLF.
        if (number == 1 && line.starts_with("\xEF\xBB\xBF")) line.erase(0, 3);
        line = trim(line);
        if (line.empty() || line[0] == '#' || line[0] == ';') continue;
        string where = "Zeile " + to_string(number) + ": ";
        size_t eq = line.find('=');
        if (eq == string::npos) {
            c.error = where + "Schluessel=Wert erwartet";
            break;
        }
        string key = lower(trim(line.substr(0, eq))), value = trim(line.substr(eq + 1));
        if (key == "aktiv") {
            sawActive = true;
            string v = lower(value);
            if (v == "1" || v == "ja") c.active = true;
            else if (v == "0" || v == "nein") c.active = false;
            else c.error = where + "aktiv=1 oder aktiv=0";
        } else if (key == "server") {
            server = value;
        } else if (key == "passwort") {
            c.password = value;
        } else if (key == "intervall") {
            bool digits = !value.empty() && value.size() <= 4 && value.find_first_not_of("0123456789") == string::npos;
            c.interval = digits ? atoi(value.c_str()) : 0;
            if (c.interval < 15 || c.interval > 1440) c.error = where + "intervall in Minuten, 15 bis 1440";
        } else if (key == "profil") {
            size_t gap = value.find_first_of(" \t");
            Profile p{trim(gap == string::npos ? "" : value.substr(gap + 1)), lower(value.substr(0, gap))};
            if (!validHex(p.uid, 32)) c.error = where + "profil=<32-stellige Benutzer-ID> <Profilname>";
            else if (p.name.empty() || p.name.size() > 32) c.error = where + "Profilname fehlt oder ist zu lang";
            else c.profiles.push_back(p);
        } else {
            c.error = where + "unbekannter Schluessel " + key.substr(0, 40);
        }
    }
    fclose(file);
    if (c.error.empty() && !sawActive) c.error = "aktiv= fehlt";
    if (c.error.empty() && !parseServer(server, c)) c.error = "server= braucht eine Adresse wie http://192.168.1.20:8080";
    if (c.error.empty() && c.profiles.empty()) c.error = "kein profil= eingetragen";
    for (size_t i = 0; c.error.empty() && i < c.profiles.size(); i++)
        for (size_t j = 0; j < i; j++)
            if (c.profiles[i].name == c.profiles[j].name || c.profiles[i].uid == c.profiles[j].uid)
                c.error = "Profil " + c.profiles[i].name + " oder seine Benutzer-ID ist doppelt eingetragen";
    if (!c.error.empty()) c.active = false;
    return c;
}

// ---------------------------------------------------------------- Laeuft ein Spiel?

enum class Activity { Idle, Game, Applet, Unknown };

// Im Zweifel "laeuft": ein Spielstand, den ein Spiel gerade schreibt, wird nicht angefasst.
static Activity activity() {
    if (!g_pm) return Activity::Unknown;
    u64 pid = 0;
    Result rc = pmdmntGetApplicationProcessId(&pid);
    if (R_SUCCEEDED(rc)) return Activity::Game;
    if (rc != PROCESS_NOT_FOUND) return Activity::Unknown;
    rc = pmdmntGetProcessId(&pid, ALBUM);
    if (R_SUCCEEDED(rc)) return Activity::Applet;
    return rc == PROCESS_NOT_FOUND ? Activity::Idle : Activity::Unknown;
}

static const char* describe(Activity a) {
    switch (a) {
    case Activity::Game: return "Spiel laeuft - Spielstaende bleiben unberuehrt";
    case Activity::Applet: return "Album oder Homebrew-App offen - warte";
    case Activity::Unknown: return "Spielerkennung nicht verfuegbar - Spielstaende bleiben unberuehrt";
    default: return "keine Anwendung offen";
    }
}

// ---------------------------------------------------------------- HTTP

static bool networkReady(int waitSeconds) {
    if (!g_sockets) {
        // Die Werte des uNSS-Sysmoduls, auf echter Hardware mit Uploads erprobt. Der Speicher der Socketschicht
        // (104 KiB, aus dem Heap) ist die Summe der Hoechstwerte. Version 0.1.0 hatte nur 56 KiB und sendete
        // blockierend in 32-KiB-Stuecken: der erste Upload von 3,4 MB blieb auf der OLED ohne Fehler stehen.
        static const SocketInitConfig config = {
            .tcp_tx_buf_size = 0x2000,
            .tcp_rx_buf_size = 0x4000,
            .tcp_tx_buf_max_size = 0x8000,
            .tcp_rx_buf_max_size = 0x10000,
            .udp_tx_buf_size = 0x800,
            .udp_rx_buf_size = 0x1000,
            .sb_efficiency = 1,
            .num_bsd_sessions = 2,
            .bsd_service_type = BsdServiceType_User,
        };
        g_sockets = R_SUCCEEDED(socketInitialize(&config));
    }
    if (!g_nifm) g_nifm = R_SUCCEEDED(nifmInitialize(NifmServiceType_User));
    if (!g_sockets || !g_nifm) {
        logLine("Netzwerkdienste nicht verfuegbar");
        return false;
    }
    for (int i = 0;; i++) {
        u32 ip = 0;
        if (R_SUCCEEDED(nifmGetCurrentIpAddress(&ip)) && ip) return true;
        if (i >= waitSeconds) return false;
        svcSleepThread(1000000000ULL);
    }
}

struct Reply {
    int status = 0;
    string body, error;
    bool truncated = false;
};

static string escape(const string& s) {
    static const char* const digits = "0123456789ABCDEF";
    string out;
    for (unsigned char c : s) {
        bool plain = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || strchr("-._~", c);
        if (plain && c) out += char(c);
        else out += string("%") + digits[c >> 4] + digits[c & 15];
    }
    return out;
}

static string base64(const string& in) {
    static const char* const table = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    string out;
    for (size_t i = 0; i < in.size(); i += 3) {
        u32 n = u32((unsigned char)in[i]) << 16;
        if (i + 1 < in.size()) n |= u32((unsigned char)in[i + 1]) << 8;
        if (i + 2 < in.size()) n |= u32((unsigned char)in[i + 2]);
        out += table[n >> 18 & 63];
        out += table[n >> 12 & 63];
        out += i + 1 < in.size() ? table[n >> 6 & 63] : '=';
        out += i + 2 < in.size() ? table[n & 63] : '=';
    }
    return out;
}

static int connectTo(const Config& c, string& error) {
    addrinfo hints{}, *found = nullptr;
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(c.host.c_str(), to_string(c.port).c_str(), &hints, &found) != 0 || !found) {
        error = "Adresse " + c.host + " nicht aufloesbar - server= pruefen";
        return -1;
    }
    int fd = socket(found->ai_family, found->ai_socktype, found->ai_protocol);
    if (fd < 0) {
        freeaddrinfo(found);
        error = "kein Socket frei";
        return -1;
    }
    int flags = fcntl(fd, F_GETFL, 0);
    fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    int rc = connect(fd, found->ai_addr, found->ai_addrlen);
    freeaddrinfo(found);
    if (rc != 0 && errno != EINPROGRESS) {
        error = string("Server nicht erreichbar: ") + strerror(errno);
        close(fd);
        return -1;
    }
    if (rc != 0) {
        pollfd ready{fd, POLLOUT, 0};
        int soError = 0;
        socklen_t length = sizeof(soError);
        int n = poll(&ready, 1, CONNECT_TIMEOUT_MS);
        if (n <= 0 || getsockopt(fd, SOL_SOCKET, SO_ERROR, &soError, &length) != 0 || soError) {
            error = n <= 0 ? "keine Antwort vom Server (Zeitlimit) - Netz, IP und Port pruefen"
                           : string("Server nicht erreichbar: ") + strerror(soError);
            close(fd);
            return -1;
        }
    }
    // Der Socket bleibt nicht blockierend. Jedes Warten laeuft ueber poll() mit Zeitlimit: so kann eine stehende
    // Verbindung den Dienst nicht anhalten, und das Protokoll sagt, wo es stehen blieb.
    return fd;
}

static u64 millis() { return armGetSystemTick() / (armGetSystemTickFreq() / 1000); }

static bool waitFor(int fd, short events) {
    pollfd ready{fd, events, 0};
    int n;
    do n = poll(&ready, 1, IO_TIMEOUT_MS);
    while (n < 0 && errno == EINTR);
    return n > 0;
}

// Bereit gemeldet, aber gerade kein Platz oder nichts da. ENOBUFS: die Socketschicht hat keinen Speicher frei.
static bool busy(int e) { return e == EAGAIN || e == EWOULDBLOCK || e == EINTR || e == ENOBUFS; }

static string kb(u64 bytes) { return to_string((bytes + 1023) / 1024); }

// Sendet alles oder sagt in why, warum nicht. Ohne Fortschritt wird hoechstens IO_TIMEOUT_MS gewartet.
static bool sendAll(int fd, const void* data, size_t size, u64& done, string& why) {
    auto p = static_cast<const char*>(data);
    u64 since = millis();
    while (size) {
        if (!waitFor(fd, POLLOUT)) {
            why = "Server nimmt nichts mehr an (Zeitlimit)";
            return false;
        }
        ssize_t n = send(fd, p, min(size, SEND_CHUNK), MSG_NOSIGNAL | MSG_DONTWAIT);
        int e = errno;
        if (n > 0) {
            p += n;
            size -= size_t(n);
            done += u64(n);
            since = millis();
        } else if (n < 0 && busy(e)) {
            if (millis() - since >= u64(IO_TIMEOUT_MS)) {
                why = "kein Platz im Sendepuffer (Fehler " + to_string(e) + ")";
                return false;
            }
            svcSleepThread(20000000ULL);
        } else {
            why = n == 0 ? string("Verbindung geschlossen") : "Fehler " + to_string(e) + " (" + strerror(e) + ")";
            return false;
        }
    }
    return true;
}

// Kopf und, falls angegeben, der ganze Rumpf sind da. Dann muss nicht auf das Schliessen gewartet werden.
static bool complete(const string& raw) {
    size_t end = raw.find("\r\n\r\n");
    if (end == string::npos) return false;
    string headers = lower(raw.substr(0, end));
    size_t at = headers.find("\r\ncontent-length:");
    return at != string::npos && raw.size() - end - 4 >= size_t(strtoull(headers.c_str() + at + 17, nullptr, 10));
}

// Eine Anfrage mit "Connection: close". Der Rumpf eines POST kommt aus einer Datei. Die Antwort ist hoechstens
// 16 KiB gross; mehr wird nicht gelesen. So kann auch ein alter Server keinen Spielstand ausliefern.
static Reply request(const Config& c, const char* method, const string& path, FILE* body, u64 size) {
    Reply reply;
    int fd = connectTo(c, reply.error);
    if (fd < 0) return reply;
    string head = string(method) + " " + c.base + path + " HTTP/1.1\r\nHost: " + c.host +
                  (c.port == 80 ? "" : ":" + to_string(c.port)) +
                  "\r\nUser-Agent: savekeeper-sysmodule/" VERSION
                  "\r\nX-Savekeeper: keeper-v1\r\nX-Savekeeper-Mode: upload-only"
                  "\r\nX-Savekeeper-Features: first-copy backup\r\nConnection: close\r\n";
    if (!c.password.empty()) head += "Authorization: Basic " + base64("oled:" + c.password) + "\r\n";
    if (body) head += "Content-Type: application/octet-stream\r\nContent-Length: " + to_string(size) + "\r\n";
    head += "\r\n";
    u64 headSent = 0, done = 0;
    string why;
    bool sent = sendAll(fd, head.data(), head.size(), headSent, why);
    for (u64 left = body ? size : 0; sent && left;) {
        size_t n = fread(g_buffer, 1, size_t(min<u64>(left, sizeof(g_buffer))), body);
        if (!n) {
            reply.error = "Zwischenspeicher auf der SD nicht lesbar";
            close(fd);
            return reply;
        }
        sent = sendAll(fd, g_buffer, n, done, why);
        left -= n;
    }
    // Auch nach einem Sendefehler lesen: der Server antwortet bei 401 oder 400, bevor er alles gelesen hat.
    string raw;
    char chunk[2048];
    bool silent = false;
    u64 since = millis();
    while (raw.size() <= REPLY_LIMIT + 4096 && !complete(raw)) {
        if (!waitFor(fd, POLLIN)) {
            silent = true;
            break;
        }
        ssize_t n = recv(fd, chunk, sizeof(chunk), MSG_DONTWAIT);
        int e = errno;
        if (n < 0 && busy(e)) {
            if (millis() - since >= u64(IO_TIMEOUT_MS)) {
                silent = true;
                break;
            }
            svcSleepThread(20000000ULL);
            continue;
        }
        if (n <= 0) break;
        raw.append(chunk, size_t(n));
        since = millis();
    }
    close(fd);
    size_t end = raw.find("\r\n\r\n");
    if (!raw.starts_with("HTTP/1.") || raw.size() < 12 || end == string::npos) {
        if (!sent) {
            reply.error = body ? "Senden abgebrochen bei " + kb(done) + " von " + kb(size) + " KB - " + why
                               : "Anfrage nicht gesendet - " + why;
        } else {
            reply.error = silent ? "keine Antwort vom Server (Zeitlimit)" : "keine gueltige Antwort vom Server";
        }
        return reply;
    }
    reply.status = atoi(raw.c_str() + 9);
    string headers = lower(raw.substr(0, end));
    reply.body = raw.substr(end + 4);
    if (size_t at = headers.find("\r\ncontent-length:"); at != string::npos) {
        size_t length = size_t(strtoull(headers.c_str() + at + 17, nullptr, 10));
        if (reply.body.size() > length) reply.body.resize(length);
        reply.truncated = reply.body.size() < length;
    }
    if (reply.body.size() > REPLY_LIMIT) {
        reply.body.resize(REPLY_LIMIT);
        reply.truncated = true;
    }
    if (headers.find("\r\ntransfer-encoding:") != string::npos) reply.error = "unerwartete Antwort (chunked)";
    return reply;
}

static string explain(const Reply& r) {
    if (!r.error.empty()) return r.error;
    string message;
    const string key = "\"error\": \"";
    if (size_t at = r.body.find(key); at != string::npos) {
        at += key.size();
        message = r.body.substr(at, min<size_t>(r.body.find('"', at) - at, 120));
    }
    string text = "HTTP " + to_string(r.status) + (message.empty() ? "" : ": " + message);
    if (r.status == 401) return text + " - passwort= in config.ini pruefen";
    if (message == "Console sync disabled") return text + " - am Server UNSS_ENABLED=true setzen";
    if (r.status == 503) return text + " - Sicherung laeuft gerade";
    return text;
}

// ---------------------------------------------------------------- Spielstand lesen

struct Entry {
    string path;
    u64 size;
};

enum class Local { Ok, NoSave, Empty, TooBig, Invalid, Unreadable };

struct Snapshot {
    Local status = Local::Unreadable;
    string note;
    u8 digest[32]{};  // SHA-256 des ganzen Pakets, wie die Pruefdatei der App
    u64 size = 0;
};

static string resultText(Result rc) {
    char text[16];
    snprintf(text, sizeof(text), "%04u-%04u", unsigned(2000 + R_MODULE(rc)), unsigned(R_DESCRIPTION(rc)));
    return text;
}

// Dieselbe Pruefung wie in der App: was der Server ablehnen wuerde, wird gar nicht erst gesendet.
static bool safePath(const string& p) {
    if (p.empty() || p.size() > 480 || p.back() == '/' || p.find_first_of("\\:*?\"<>|") != string::npos) return false;
    for (unsigned char c : p)
        if (c < 32 || c == 127) return false;
    for (size_t start = 0; start <= p.size();) {
        size_t end = p.find('/', start);
        if (end == string::npos) end = p.size();
        string part = p.substr(start, end - start);
        if (part.empty() || part.size() > 255 || part.back() == '.' || part.back() == ' ') return false;
        start = end + 1;
    }
    return true;
}

static Local listFiles(const string& prefix, int depth, vector<Entry>& files, u64& packet, string& note) {
    if (depth >= 32) {
        note = "zu viele Unterordner";
        return Local::Invalid;
    }
    DIR* dir = opendir((ROOT + prefix).c_str());
    if (!dir) {
        note = "Ordner nicht lesbar";
        return Local::Unreadable;
    }
    Local status = Local::Ok;
    while (status == Local::Ok) {
        errno = 0;
        struct dirent* entry = readdir(dir);
        if (!entry) {
            if (errno) note = "Lesefehler", status = Local::Unreadable;
            break;
        }
        string name = entry->d_name;
        if (name == "." || name == "..") continue;
        string rel = prefix + name;
        struct stat st{};
        if (!safePath(rel)) {
            note = "Dateiname nicht uebertragbar: " + rel.substr(0, 80);
            status = Local::Invalid;
        } else if (stat((ROOT + rel).c_str(), &st) != 0) {
            note = "Pfad nicht lesbar";
            status = Local::Unreadable;
        } else if (S_ISDIR(st.st_mode)) {
            status = listFiles(rel + "/", depth + 1, files, packet, note);
        } else if (!S_ISREG(st.st_mode) || st.st_size < 0) {
            note = "unbekannter Eintrag: " + rel.substr(0, 80);
            status = Local::Invalid;
        } else {
            packet += 8 + rel.size() + u64(st.st_size);
            if (files.size() >= MAX_FILES || packet > LIMIT) {
                note = "mehr als 16 MiB oder 1024 Dateien - nur mit JKSV sichern";
                status = Local::TooBig;
            } else {
                files.push_back({rel, u64(st.st_size)});
            }
        }
    }
    closedir(dir);
    return status;
}

// Haengt den Spielstand nur lesend ein und erzeugt das Paket der App (SK01, Dateien nach Namen sortiert,
// SHA-256 am Ende). Mit out wird es dabei auf die SD geschrieben, sonst nur die Pruefsumme berechnet.
// Der Spielstand bleibt nur so lange eingehaengt, wie das Lesen dauert.
static Snapshot readSave(AccountUid uid, u64 app, FILE* out) {
    Snapshot s;
    Result rc = fsdevMountSaveDataReadOnly(MOUNT, app, uid);
    if (R_FAILED(rc)) {
        if (R_MODULE(rc) == 2 && R_DESCRIPTION(rc) == 1002) s.status = Local::NoSave;
        else s.note = "Speicher belegt oder nicht lesbar (" + resultText(rc) + ")";
        return s;
    }
    vector<Entry> files;
    u64 packet = 4 + 32;
    s.status = listFiles("", 0, files, packet, s.note);
    u64 content = 0;
    for (const Entry& f : files) content += f.size;
    if (s.status == Local::Ok && content == 0) s.status = Local::Empty;
    if (s.status == Local::Ok) {
        sort(files.begin(), files.end(), [](const Entry& a, const Entry& b) { return a.path < b.path; });
        Sha256Context body, whole;
        sha256ContextCreate(&body);
        sha256ContextCreate(&whole);
        bool ok = true;
        auto feed = [&](const void* data, size_t n, bool trailer) {
            if (!trailer) sha256ContextUpdate(&body, data, n);
            sha256ContextUpdate(&whole, data, n);
            if (out && fwrite(data, 1, n, out) != n) ok = false;
        };
        feed("SK01", 4, false);
        for (const Entry& f : files) {
            u8 head[8];
            for (int i = 0; i < 4; i++) {
                head[i] = u8(f.path.size() >> (8 * i));
                head[4 + i] = u8(f.size >> (8 * i));
            }
            feed(head, 8, false);
            feed(f.path.data(), f.path.size(), false);
            FILE* in = fopen((ROOT + f.path).c_str(), "rb");
            u64 left = f.size;
            while (in && left) {
                size_t n = fread(g_buffer, 1, size_t(min<u64>(left, sizeof(g_buffer))), in);
                if (!n) break;
                feed(g_buffer, n, false);
                left -= n;
            }
            ok = ok && in && left == 0 && fgetc(in) == EOF;
            if (in) fclose(in);
            if (!ok) break;
        }
        if (ok) {
            u8 trailer[32];
            sha256ContextGetHash(&body, trailer);
            feed(trailer, 32, true);
            sha256ContextGetHash(&whole, s.digest);
            s.size = packet;
        }
        if (!ok) {
            s.status = Local::Unreadable;
            s.note = out ? "Datei nicht lesbar oder SD voll" : "Datei nicht lesbar";
        }
    }
    fsdevUnmountDevice(MOUNT);
    return s;
}

// ---------------------------------------------------------------- Abgleich

struct Saved {
    string digest, answer;
};
// Schluessel: OLED-Konto, Switch-2-Benutzer-ID, Title-ID
using State = map<string, Saved>;
using Notes = map<string, string>;

static State loadState() {
    State state;
    FILE* file = fopen(STATE_PATH, "r");
    // Abbruch zwischen Loeschen und Umbenennen: die neue Fassung liegt noch unter state.tmp.
    if (!file) file = fopen(STATE_TMP_PATH, "r");
    if (!file) return state;
    char oled[40], user[40], title[24], digest[72], answer[16];
    while (fscanf(file, "%39s %39s %23s %71s %15s", oled, user, title, digest, answer) == 5)
        state[string(oled) + " " + user + " " + title] = {digest, answer};
    fclose(file);
    return state;
}

static void saveState(const State& state) {
    FILE* file = fopen(STATE_TMP_PATH, "w");
    bool ok = file;
    for (const auto& [key, saved] : state)
        if (ok) ok = fprintf(file, "%s %s %s\n", key.c_str(), saved.digest.c_str(), saved.answer.c_str()) > 0;
    if (file) ok = fclose(file) == 0 && ok;
    if (!ok) {
        remove(STATE_TMP_PATH);
        logLine("state.txt nicht beschreibbar - SD pruefen");
        return;
    }
    remove(STATE_PATH);
    rename(STATE_TMP_PATH, STATE_PATH);
}

static void note(Notes& notes, const string& key, const string& text) {
    if (notes[key] == text) return;
    notes[key] = text;
    logLine(text);
}

static string hex(const u8* data, size_t n) {
    static const char* const digits = "0123456789abcdef";
    string out;
    for (size_t i = 0; i < n; i++) out += string(1, digits[data[i] >> 4]) + digits[data[i] & 15];
    return out;
}

static bool findUser(const string& name, AccountUid& out, string& why) {
    AccountUid users[ACC_USER_LIST_SIZE]{};
    s32 count = 0;
    if (R_FAILED(accountListAllUsers(users, ACC_USER_LIST_SIZE, &count))) {
        why = "Konten nicht lesbar";
        return false;
    }
    int found = 0;
    for (s32 i = 0; i < count; i++) {
        AccountProfile profile{};
        AccountProfileBase base{};
        if (R_FAILED(accountGetProfile(&profile, users[i]))) continue;
        Result rc = accountProfileGet(&profile, nullptr, &base);
        accountProfileClose(&profile);
        if (R_SUCCEEDED(rc) && string(base.nickname, strnlen(base.nickname, sizeof(base.nickname))) == name) {
            out = users[i];
            found++;
        }
    }
    if (found != 1) why = found ? "Profilname mehrfach auf der OLED" : "Profil nicht auf der OLED (Gross-/Kleinschreibung?)";
    return found == 1;
}

enum class Step { Next, Failed, Stop, Interrupted };

struct Round {
    const Config& config;
    State state;
    Notes& notes;
    int checked = 0, uploaded = 0;
};

// Die Kontospielstaende dieses Profils auf der OLED. So kommen auch Spiele auf den Server, die es nur hier gibt.
static vector<string> ownTitles(AccountUid uid, string& why) {
    vector<string> titles;
    FsSaveDataInfoReader reader;
    Result rc = fsOpenSaveDataInfoReader(&reader, FsSaveDataSpaceId_User);
    if (R_FAILED(rc)) {
        why = resultText(rc);
        return titles;
    }
    FsSaveDataInfo info[16];
    s64 n = 0;
    while (R_SUCCEEDED(rc = fsSaveDataInfoReaderRead(&reader, info, 16, &n)) && n > 0)
        for (s64 i = 0; i < n; i++)
            if (info[i].save_data_type == FsSaveDataType_Account && info[i].application_id &&
                info[i].uid.uid[0] == uid.uid[0] && info[i].uid.uid[1] == uid.uid[1]) {
                char id[17];
                snprintf(id, sizeof(id), "%016llx", (unsigned long long)info[i].application_id);
                titles.push_back(id);
            }
    fsSaveDataInfoReaderClose(&reader);
    if (R_FAILED(rc)) why = resultText(rc);
    sort(titles.begin(), titles.end());
    titles.erase(unique(titles.begin(), titles.end()), titles.end());
    return titles;
}

// onlyHere: ein Spiel, das die Switch 2 fuer dieses Profil nicht hat. Es wird nur gesichert.
static Step syncTitle(Round& r, const Profile& p, AccountUid uid, const string& oledId, const string& route,
                      const string& title, bool onlyHere) {
    const string key = oledId + " " + p.uid + " " + title;
    const string who = p.name + " " + title + ": ";
    // Dieselbe Datei wie in der App. Sie sagt der App, welchen Stand der Server zuletzt von hier kennt.
    const string marker = string(HOME) + oledId + "-" + p.uid + "-" + title + ".sha";
    struct stat st{};
    if (stat((marker + ".teil").c_str(), &st) == 0) {
        // Die App wurde beim Fuellen eines leeren Speicherplatzes unterbrochen. Das ist kein Fortschritt.
        note(r.notes, key, who + "Uebernahme der App nicht abgeschlossen (.teil) - erst die App erneut starten");
        return Step::Next;
    }
    if (activity() != Activity::Idle) return Step::Interrupted;
    const u64 app = strtoull(title.c_str(), nullptr, 16);
    Snapshot first = readSave(uid, app, nullptr);
    switch (first.status) {
    case Local::Ok: break;
    case Local::NoSave: return Step::Next;
    case Local::Empty: note(r.notes, key, who + "leer - nichts hochzuladen"); return Step::Next;
    case Local::Unreadable: note(r.notes, key, who + first.note); return Step::Failed;
    default: note(r.notes, key, who + first.note); return Step::Next;
    }
    r.checked++;
    const string digest = hex(first.digest, 32);
    auto saved = r.state.find(key);
    if (saved != r.state.end() && saved->second.digest == digest) return Step::Next;  // seit der letzten Antwort gleich

    // Geaendert: noch einmal lesen, diesmal in den Zwischenspeicher auf der SD. Dann ist der Spielstand
    // wieder frei, bevor das Netz ins Spiel kommt.
    if (activity() != Activity::Idle) return Step::Interrupted;
    FILE* out = fopen(STAGE_PATH, "wb");
    if (!out) {
        note(r.notes, key, who + "SD nicht beschreibbar");
        return Step::Failed;
    }
    Snapshot staged = readSave(uid, app, out);
    bool written = fclose(out) == 0 && staged.status == Local::Ok;
    if (!written || memcmp(staged.digest, first.digest, 32) != 0) {
        remove(STAGE_PATH);
        note(r.notes, key, who + "Stand hat sich beim Lesen geaendert - naechster Durchlauf");
        return Step::Failed;
    }
    FILE* in = fopen(STAGE_PATH, "rb");
    Reply reply;
    const u64 started = millis();
    if (in) {
        reply = request(r.config, "POST", route + "/" + title, in, staged.size);
        fclose(in);
    } else {
        reply.error = "Zwischenspeicher auf der SD nicht lesbar";
    }
    remove(STAGE_PATH);
    const string took = " (" + kb(staged.size) + " KB, " + to_string((millis() - started + 500) / 1000) + " s)";

    string answer, text;
    if (!reply.error.empty() || reply.status == 401 || reply.status >= 500) {
        note(r.notes, key, who + "nicht hochgeladen - " + explain(reply));
        return Step::Stop;
    }
    if (reply.status != 200) {
        // Der Server lehnt diesen Stand ab. Erst eine Aenderung auf der OLED loest einen neuen Versuch aus.
        answer = "HTTP" + to_string(reply.status);
        text = "abgelehnt - " + explain(reply);
    } else if (reply.body.starts_with("SK01")) {
        // Ein Server ohne den Modus "nur hochladen" schickt den neueren Switch-2-Stand. Er wird verworfen.
        answer = "BEHIND";
        text = "Switch 2 ist neuer - Antwort verworfen, OLED unveraendert. Zum Uebernehmen Savekeeper OLED starten";
    } else if (reply.truncated) {
        note(r.notes, key, who + "Antwort unvollstaendig - naechster Durchlauf");
        return Step::Stop;
    } else if (reply.body == "EQUAL") {
        answer = reply.body;
        text = "gleich wie auf der Switch 2 - synchronisiert";
    } else if (reply.body == "STORED") {
        answer = reply.body;
        text = onlyHere ? "nur auf der OLED - gesichert" : "hochgeladen, Switch 2 ausstehend";
    } else if (reply.body == "BEHIND") {
        answer = reply.body;
        text = "Switch 2 ist neuer - OLED unveraendert. Zum Uebernehmen Savekeeper OLED starten";
    } else if (reply.body == "REVIEW") {
        answer = reply.body;
        text = "Konflikt oder erster Abgleich - in der Weboberflaeche entscheiden, nichts gespeichert";
    } else {
        note(r.notes, key, who + "unbekannte Antwort - naechster Durchlauf");
        return Step::Stop;
    }
    // Diese Antworten bestaetigen, dass der Server genau diesen Stand von der OLED kennt. Erst mit der Pruefdatei
    // uebernimmt die App einen neueren Switch-2-Stand. Ein Paket eines alten Servers zaehlt nicht.
    if (answer == "EQUAL" || answer == "STORED" || reply.body == "BEHIND") {
        FILE* file = fopen(marker.c_str(), "wb");
        bool ok = file && fwrite(first.digest, 1, 32, file) == 32;
        if (file) ok = fclose(file) == 0 && ok;
        if (!ok) logLine(who + "Pruefdatei der App nicht geschrieben");
        if (answer == "STORED") r.uploaded++;
    }
    r.notes[key] = "";
    logLine(who + text + took);
    r.state[key] = {digest, answer};
    saveState(r.state);
    return Step::Next;
}

enum class Outcome { Done, Retry, Interrupted };

static Outcome runRound(const Config& config, Notes& notes, const char* why) {
    logFormat("Durchlauf (%s)", why);
    if (!networkReady(NETWORK_WAIT)) {
        logLine("kein Netzwerk - neuer Versuch in 5 Minuten");
        return Outcome::Retry;
    }
    Round r{config, loadState(), notes};
    Outcome outcome = Outcome::Done;
    for (const Profile& p : config.profiles) {
        AccountUid uid{};
        string problem;
        if (!findUser(p.name, uid, problem)) {
            note(notes, "profil " + p.name, p.name + ": " + problem);
            continue;
        }
        notes["profil " + p.name] = "";
        char oledId[40];
        snprintf(oledId, sizeof(oledId), "%016llx%016llx", (unsigned long long)uid.uid[0], (unsigned long long)uid.uid[1]);
        const string route = "/users/" + escape(p.name) + "/keeper/" + p.uid;
        Reply list = request(config, "GET", route, nullptr, 0);
        if (!list.error.empty() || list.status != 200 || list.truncated) {
            logLine(p.name + ": Spieleliste nicht abrufbar - " + (list.truncated ? "Antwort unvollstaendig" : explain(list)));
            return Outcome::Retry;
        }
        vector<string> offered;
        for (size_t start = 0; start < list.body.size();) {
            size_t end = list.body.find('\n', start);
            if (end == string::npos) end = list.body.size();
            // "<Spiel> first": auf der Switch 2 hat dieses Profil das Spiel noch nicht. Ein OLED-Stand geht
            // trotzdem hoch, der Server legt daraus den Switch-2-Ordner an.
            string title = list.body.substr(start, end - start);
            if (title.ends_with(" first")) title.resize(title.size() - 6);
            start = end + 1;
            if (!validHex(title, 16)) {
                logLine(p.name + ": ungueltige Spieleliste vom Server");
                return Outcome::Retry;
            }
            offered.push_back(title);
        }
        vector<pair<string, bool>> titles;
        for (const string& title : offered) titles.push_back({title, false});
        string why;
        for (const string& title : ownTitles(uid, why))
            if (find(offered.begin(), offered.end(), title) == offered.end()) titles.push_back({title, true});
        if (!why.empty()) note(notes, "liste " + p.name, p.name + ": eigene Spielstaende nicht lesbar (" + why + ")");
        else notes["liste " + p.name] = "";
        for (const auto& [title, onlyHere] : titles) {
            Step step = syncTitle(r, p, uid, oledId, route, title, onlyHere);
            if (step == Step::Interrupted) {
                logLine("Anwendung gestartet - Durchlauf abgebrochen, geht nach dem Beenden weiter");
                return Outcome::Interrupted;
            }
            if (step == Step::Stop) return Outcome::Retry;
            if (step == Step::Failed) outcome = Outcome::Retry;
        }
    }
    logFormat("Durchlauf fertig: %d Spielstaende gelesen, %d neu hochgeladen", r.checked, r.uploaded);
    return outcome;
}

// ---------------------------------------------------------------- Hauptschleife

static u64 seconds() { return armGetSystemTick() / armGetSystemTickFreq(); }
static void sleepSeconds(u64 s) { svcSleepThread(s * 1000000000ULL); }

// Beim Start kann die SD noch fehlen. Erst wenn das Protokoll schreibbar ist, geht es los.
static bool waitForSdCard(int maxSeconds) {
    for (int i = 0; i < maxSeconds; i++) {
        mkdir("sdmc:/switch", 0777);
        mkdir("sdmc:/switch/Savekeeper", 0777);
        mkdir("sdmc:/switch/Savekeeper/sysmodule", 0777);
        if (FILE* file = fopen(LOG_PATH, "a")) {
            fclose(file);
            return true;
        }
        sleepSeconds(1);
    }
    return false;
}

int main() {
    if (!waitForSdCard(60)) return 0;
    logLine("--- Savekeeper-Dienst " VERSION " gestartet (nur hochladen) ---");
    logResourceLimits("beim Start");

    // Ist der letzte Lauf nicht sauber zu Ende gegangen? Dann zuerst klaeren, ob es an uns lag.
    const int fatalNow = countFatalReports(), ownNow = countOwnCrashReports();
    int fatalBefore = 0, ownBefore = -1;
    Phase phase = Phase::Boot;
    int backoff = 0;
    if (RunMarker::read(fatalBefore, phase, ownBefore)) {
        const bool weCrashed = ownBefore >= 0 && ownNow > ownBefore;
        const bool systemCrashed = fatalNow > fatalBefore;
        if (weCrashed || systemCrashed) {
            const int strikes = CrashStrikes::read() + 1;
            CrashStrikes::write(strikes);
            logFormat(weCrashed ? "letzter Lauf abgestuerzt (Absturzbericht mit unserer ID), Nr. %d"
                           : "letzter Lauf endete mit einem Systemabsturz (fatal_reports), Nr. %d - kann auch fremd sein",
                 strikes);
            if (phase == Phase::Boot) {
                logLine("das war beim Start - Dienst schaltet sich ab, damit die Konsole startet");
                logLine("wieder einschalten: flags/boot2.flag.crashed in boot2.flag umbenennen");
                disableSelf();
                RunMarker::clear();
                return 0;
            }
            if (systemCrashed && strikes >= 2) {
                logLine("die Konsole ist zweimal waehrend eines Durchlaufs abgestuerzt - Dienst schaltet sich ab");
                logLine("wieder einschalten: flags/boot2.flag.crashed in boot2.flag umbenennen");
                disableSelf();
                RunMarker::clear();
                return 0;
            }
            backoff = systemCrashed ? BACKOFF_MAX_MINUTES : backoffMinutes(strikes);
            logFormat("das war waehrend eines Durchlaufs - Pause fuer %d Minuten, dann neuer Versuch", backoff);
        } else {
            logLine("letzter Lauf nicht beendet, keine neuen Berichte in crash_reports oder fatal_reports - weiter");
        }
    }
    RunMarker::write(Phase::Boot);

    Config config = loadConfig();
    if (!config.active) {
        logLine(config.error.empty() ? "aktiv=0 - Dienst beendet sich bis zum naechsten Neustart"
                                     : "config.ini: " + config.error + " - Dienst beendet sich, nach dem Korrigieren neu starten");
        RunMarker::clear();
        return 0;
    }

    // Erst die anderen Systemmodule starten lassen. Dabei mitschreiben, falls doch etwas knapp wird.
    for (u64 elapsed = 0; elapsed < STARTUP_GRACE; elapsed += 5) {
        logPoolsBrief(("+" + to_string(elapsed) + "s").c_str());
        sleepSeconds(5);
    }
    g_accounts = R_SUCCEEDED(accountInitialize(AccountServiceType_System));
    // pm:dmnt jetzt oeffnen und offen halten. Fehlt es, gilt jede Anwendung als laufend.
    g_pm = R_SUCCEEDED(pmdmntInitialize());
    if (!g_accounts || !g_pm) {
        logLine("Systemdienste (Konten oder pm) nicht verfuegbar - Dienst beendet sich");
        closeServices();
        RunMarker::clear();
        return 0;
    }
    logResourceLimits("nach dem Oeffnen der Dienste");

    const u64 started = seconds();
    const u64 backoffUntil = started + u64(backoff) * 60;
    bool markerCleared = false, pending = false, ran = false;
    u64 lastRound = 0, retryAt = 0;
    string lastState;
    Notes notes;
    while (true) {
        config = loadConfig();
        string now = config.active ? "" : config.error.empty() ? "aktiv=0 - pausiert" : "config.ini: " + config.error + " - pausiert";
        if (config.active) {
            const Activity a = activity();
            if (a != Activity::Idle) {
                now = describe(a);
                if (a != Activity::Unknown) pending = true;
            } else {
                const u64 t = seconds();
                const char* why = pending ? "nach Spielende" : !ran ? "nach dem Start" : retryAt && t >= retryAt ? "Wiederholung" : "Intervall";
                const bool due = pending || !ran || (retryAt && t >= retryAt) || t >= lastRound + u64(config.interval) * 60;
                if (t < backoffUntil) {
                    now = "Pause nach Absturz";
                } else if (due) {
                    if (pending) {
                        logLine("Anwendung beendet");
                        sleepSeconds(SETTLE);
                    }
                    RunMarker::write(Phase::Round);
                    const Outcome outcome = runRound(config, notes, why);
                    RunMarker::clear();
                    CrashStrikes::reset();
                    logHeapUsage("nach dem Durchlauf");
                    ran = true;
                    lastRound = seconds();
                    pending = outcome == Outcome::Interrupted;
                    retryAt = outcome == Outcome::Retry ? lastRound + RETRY : 0;
                }
            }
        }
        if (now != lastState) {
            // Nach einer Anwendung meldet sich der Durchlauf selbst ("Anwendung beendet").
            if (!now.empty()) logLine(now);
            else if (lastState != describe(Activity::Game) && lastState != describe(Activity::Applet)) logLine("bereit");
            lastState = now;
        }
        // Der Start ist ueberstanden. Durchlaeufe setzen ihre eigene Markierung.
        if (!markerCleared) {
            RunMarker::clear();
            markerCleared = true;
        }
        sleepSeconds(POLL);
    }
    return 0;
}
