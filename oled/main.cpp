// Savekeeper OLED: run once after closing the game. Account saves only.
#include <switch.h>
#include <curl/curl.h>
#include <dirent.h>
#include <sys/stat.h>
#include <algorithm>
#include <array>
#include <cerrno>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using namespace std;
using Files = map<string,string>;
constexpr size_t limit = 16 << 20;
// Save data is journaled in blocks of this size.
constexpr size_t block = 0x4000;
const string root = "save:/";
const string home = "sdmc:/switch/Savekeeper/";
// Optional line 4 of config.txt: the server's UNSS_PASSWORD (or WEB_PASSWORD) for HTTP Basic auth.
static string password;
// For error hints only: the console's own LAN address and the server host from line 1.
static string consoleIp, serverHost;
static void require(bool ok, const char* error) {
    if (!ok) throw runtime_error(error);
}
static string network(const string& ip) {
    return ip.substr(0, ip.rfind('.'));
}
static bool differentNetworks() {
    bool literal = !serverHost.empty() && serverHost.find_first_not_of("0123456789.") == string::npos;
    return literal && !consoleIp.empty() && network(consoleIp) != network(serverHost);
}
static string networkHint(CURLcode code, const char* detail) {
    string text = "Netzwerkfehler " + to_string(int(code)) + ": " + (detail && *detail ? detail : curl_easy_strerror(code));
    string where = differentNetworks()
        ? "\n  OLED (" + consoleIp + ") und Server (" + serverHost + ") liegen in verschiedenen Netzen:"
          "\n  Router/Firewall muss OLED -> Server erlauben (VLAN-Regel)."
        : "";
    switch (code) {
    case CURLE_URL_MALFORMAT:
    case CURLE_COULDNT_RESOLVE_HOST:
        return text + "\n  -> Adresse in Zeile 1 der config.txt pruefen, z. B. http://192.168.1.20:8080";
    case CURLE_COULDNT_CONNECT:
        return text + "\n  -> Server nicht erreichbar: IP, Port und Container pruefen." + where;
    case CURLE_OPERATION_TIMEDOUT:
        return text + "\n  -> Keine Antwort vom Server." + where;
    default:
        return text + where;
    }
}
static string httpHint(long status, const string& body) {
    // The server answers errors as {"error": "..."}.
    string message;
    const string key = "\"error\": \"";
    if (auto start = body.find(key); start != string::npos) {
        start += key.size();
        message = body.substr(start, min<size_t>(body.find('"', start) - start, 120));
    }
    string text = "HTTP " + to_string(status) + (message.empty() ? "" : ": " + message);
    if (status == 401)
        return text + "\n  -> Server hat ein Passwort: als Zeile 4 in config.txt eintragen";
    if (message == "Console sync disabled")
        return text + "\n  -> Am Server UNSS_ENABLED=true setzen und Container neu starten";
    if (status == 503)
        return text + "\n  -> Sicherung laeuft gerade, gleich nochmal starten";
    return text + " - Server und Profil pruefen";
}
static string hashOf(const string& s) {
    string digest(32, 0);
    sha256CalculateHash(digest.data(), s.data(), s.size());
    return digest;
}
static bool validHex(const string& s, size_t n) {
    return s.size()==n && s.find_first_not_of("0123456789abcdef")==string::npos;
}
static bool safe(const string& p) {
    if (p.empty() || p.size()>480 || p.back()=='/' || p.find_first_of("\\:*?\"<>|")!=string::npos)
        return false;
    for (unsigned char c:p) if (c<32 || c==127) return false;
    istringstream input(p);
    string part;
    while (getline(input,part,'/'))
        if (part.empty() || part.size()>255 || part.back()=='.' || part.back()==' ') return false;
    return true;
}
static string encode(const Files& files) {
    string out="SK01";
    for (const auto& [path,data]:files) {
        uint32_t sizes[]={uint32_t(path.size()),uint32_t(data.size())};
        require(out.size()+8+path.size()+data.size()+32<=limit,"Spielstand zu gross");
        out.append(reinterpret_cast<char*>(sizes),8);
        out+=path;
        out+=data;
    }
    return out+hashOf(out);
}
static Files decode(const string& packet) {
    require(packet.size()>36 && packet.size()<=limit && packet.starts_with("SK01"),"Ungueltige Antwort");
    size_t end=packet.size()-32;
    require(hashOf(packet.substr(0,end))==packet.substr(end),"Pruefsumme falsch");
    Files files;
    size_t total=0;
    for(size_t i=4; i<end;) {
        require(end-i>=8 && files.size()<1024,"Ungueltiger Dateikopf");
        uint32_t sizes[2];
        memcpy(sizes,packet.data()+i,8);
        i+=8;
        require(sizes[0]<=480 && size_t(sizes[0])+sizes[1]<=end-i,"Datei unvollstaendig");
        string path=packet.substr(i,sizes[0]);
        i+=sizes[0];
        require(safe(path) && !files.count(path),"Ungueltiger Dateiname");
        files.emplace(path,packet.substr(i,sizes[1]));
        total+=sizes[1];
        i+=sizes[1];
    }
    require(total>0,"Leerer Spielstand");
    return files;
}
static size_t receive(char* p,size_t size,size_t count,void* context) {
    auto& out=*static_cast<string*>(context);
    if (!size || count>(limit-out.size())/size) return 0;
    try { out.append(p,size*count); } catch (...) { return 0; }
    return size*count;
}
static string request(const string& url, const string& data="") {
    unique_ptr<CURL,decltype(&curl_easy_cleanup)> curl(curl_easy_init(),curl_easy_cleanup);
    require(bool(curl),"HTTP-Start fehlgeschlagen");
    auto h=curl.get();
    auto list=curl_slist_append(nullptr,"X-Savekeeper: keeper-v1");
    // Also list games this person has not played on the Switch 2 yet (older servers ignore this).
    list=curl_slist_append(list,"X-Savekeeper-Features: first-copy");
    list=curl_slist_append(list,"Content-Type: application/octet-stream");
    list=curl_slist_append(list,"Expect:");
    unique_ptr<curl_slist,decltype(&curl_slist_free_all)> headers(list,curl_slist_free_all);
    string result;
    char error[CURL_ERROR_SIZE]{};
    curl_easy_setopt(h,CURLOPT_ERRORBUFFER,error);
    if(!password.empty()) {
        curl_easy_setopt(h,CURLOPT_HTTPAUTH,long(CURLAUTH_BASIC));
        curl_easy_setopt(h,CURLOPT_USERNAME,"oled");
        curl_easy_setopt(h,CURLOPT_PASSWORD,password.c_str());
    }
    curl_easy_setopt(h,CURLOPT_URL,url.c_str());
    curl_easy_setopt(h,CURLOPT_HTTPHEADER,list);
    curl_easy_setopt(h,CURLOPT_WRITEFUNCTION,receive);
    curl_easy_setopt(h,CURLOPT_WRITEDATA,&result);
    curl_easy_setopt(h,CURLOPT_NOSIGNAL,1L);
    curl_easy_setopt(h,CURLOPT_CONNECTTIMEOUT,6L);
    curl_easy_setopt(h,CURLOPT_TIMEOUT,60L);
    if(!data.empty()) {
        curl_easy_setopt(h,CURLOPT_POSTFIELDS,data.data());
        curl_easy_setopt(h,CURLOPT_POSTFIELDSIZE,long(data.size()));
    }
    CURLcode code=curl_easy_perform(h);
    if (code!=CURLE_OK) throw runtime_error(networkHint(code,error));
    long status=0;
    curl_easy_getinfo(h,CURLINFO_RESPONSE_CODE,&status);
    if (status!=200) throw runtime_error(httpHint(status,result));
    return result;
}
static void scan(Files& files,size_t& total,const string& prefix="",int depth=0) {
    require(depth<32,"Zu viele Unterordner");
    auto closeDir=[](DIR* d){closedir(d);};
    unique_ptr<DIR,decltype(closeDir)> folder(opendir((root+prefix).c_str()),closeDir);
    require(bool(folder),"Verzeichnis nicht lesbar");
    for (;;) {
        errno=0;
        auto e=readdir(folder.get());
        if(!e) { require(!errno,"Lesefehler"); break; }
        string name=e->d_name;
        if(name=="." || name=="..") continue;
        string rel=prefix+name, path=root+rel;
        struct stat st{};
        require(safe(rel) && stat(path.c_str(),&st)==0,"Pfad nicht lesbar");
        if(S_ISDIR(st.st_mode)) {scan(files,total,rel+"/",depth+1); continue;}
        require(S_ISREG(st.st_mode) && st.st_size>=0 && size_t(st.st_size)<=limit-total && files.size()<1024,"Spielstand zu gross");
        total+=st.st_size;
        string bytes(st.st_size,0);
        ifstream input(path,ios::binary);
        require(input && input.read(bytes.data(),bytes.size()) && input.peek()==EOF && !input.bad(),"Datei nicht lesbar");
        require(files.emplace(rel,move(bytes)).second,"Doppelter Pfad");
    }
}
static Files snapshot() {
    Files files;
    size_t total=0;
    scan(files,total);
    require(files.empty() || total>0,"Nur leere Dateien - bitte pruefen");
    return files;
}
struct Mounted {
    bool active=false;
    ~Mounted(){if(active) fsdevUnmountDevice("save");}
    bool open(AccountUid uid,u64 id) {
        Result rc=fsdevMountSaveData("save",id,uid);
        if(R_MODULE(rc)==2 && R_DESCRIPTION(rc)==1002) return false;
        require(R_SUCCEEDED(rc),"Speicher belegt oder nicht lesbar");
        return active=true;
    }
};
static unique_ptr<NsApplicationControlData> controlData(u64 id) {
    auto data=make_unique<NsApplicationControlData>();
    size_t size=0;
    if(R_FAILED(nsGetApplicationControlData(NsApplicationControlSource_Storage,id,data.get(),sizeof(*data),&size))
        || size<sizeof(data->nacp)) return nullptr;
    return data;
}
// Blocks to write per commit when a save has to go in steps. Half the journal leaves room
// for the file system's own blocks; without control data stay small.
static size_t stepBlocks(u64 id) {
    auto data=controlData(id);
    size_t journal=data ? size_t(data->nacp.user_account_save_data_journal_size) : 0;
    return clamp<size_t>(journal/block/2,2,64);
}
static void createAccountSave(AccountUid uid,u64 id) {
    auto data=controlData(id);
    require(bool(data),"Spieldaten fehlen");
    auto& meta=data->nacp;
    require(meta.user_account_save_data_size>0 && meta.user_account_save_data_journal_size>0,"Kein normaler Kontospielstand");
    FsSaveDataAttribute attr{};
    attr.application_id=id;
    attr.uid=uid;
    attr.save_data_type=FsSaveDataType_Account;
    FsSaveDataCreationInfo info{};
    info.save_data_size=meta.user_account_save_data_size;
    info.journal_size=meta.user_account_save_data_journal_size;
    info.available_size=0x4000;
    info.owner_id=meta.save_data_owner_id ? meta.save_data_owner_id : id;
    info.save_data_space_id=FsSaveDataSpaceId_User;
    FsSaveDataMetaInfo extra{};
    require(R_SUCCEEDED(fsCreateSaveDataFileSystem(&attr,&info,&extra)),"Anlegen fehlgeschlagen");
}
static void commit(const char* hint="") {
    Result rc=fsdevCommitDevice("save");
    if(R_SUCCEEDED(rc)) return;
    char text[64];
    snprintf(text,sizeof(text),"Speichern fehlgeschlagen (Fehler %04u-%04u)",unsigned(2000+R_MODULE(rc)),unsigned(R_DESCRIPTION(rc)));
    throw runtime_error(string(text)+hint);
}
// step 0: the slot holds progress. Everything shares one save transaction, so a failure leaves it as it was.
// step >0: the slot is empty or holds only our own unfinished transfer. One commit can't exceed the
// title's journal, which may be no larger than the save itself, so commit after that many blocks.
static void applySnapshot(const Files& before,const Files& next,size_t step) {
    if(!step) {
        require(next.size()==before.size(),"Geaenderte Dateiliste");
        for(const auto& [p,b]:before)
            require(next.count(p) && next.at(p).size()*2>=b.size(),"Dateien pruefen");
    } else for(const auto& [p,b]:before)
        require(next.count(p),"Angefangene Uebernahme passt nicht mehr - mit JKSV uebernehmen");
    require(snapshot()==before,"Lokaler Stand geaendert");
    size_t used=0;
    for(const auto& [p,b]:next) {
        auto old=before.find(p);
        if(old!=before.end() && old->second==b) continue;
        for(size_t i=0;(i=p.find('/',i))!=string::npos;i++)
            require(!mkdir((root+p.substr(0,i)).c_str(),0777) || errno==EEXIST,"Ordner nicht erstellt");
        // Same size: overwrite in place. Truncating would spend journal blocks on the allocation table.
        bool inPlace=old!=before.end() && old->second.size()==b.size();
        fstream file(root+p,ios::binary|ios::out|(inPlace ? ios::in : ios::trunc));
        used++; // folder and file entries
        for(size_t at=0;at<b.size();used++) {
            if(step && used>=step) {
                // A commit needs every file closed.
                file.close();
                require(bool(file),"Schreibfehler");
                commit();
                used=0;
                file.open(root+p,ios::binary|ios::in|ios::out);
                file.seekp(streamoff(at));
            }
            size_t n=min(b.size()-at,block);
            file.write(b.data()+at,streamsize(n));
            at+=n;
        }
        file.close();
        require(bool(file),"Schreibfehler");
    }
    require(snapshot()==next,"Kontrolle fehlgeschlagen");
    commit(step ? "" : "\n  -> OLED-Stand unveraendert. Vermutlich zu viel fuer einen Schritt: mit JKSV uebernehmen.");
}
// True if the slot holds nothing but the beginning of a transfer this app was interrupted in.
static bool unfinished(const Files& local,const string& pending) {
    ifstream file(pending,ios::binary);
    if(!file) return false;
    ostringstream packet;
    packet<<file.rdbuf();
    Files target;
    try { target=decode(packet.str()); } catch(const exception&) { return false; }
    return all_of(local.begin(),local.end(),[&](const auto& f){
        auto t=target.find(f.first);
        return t!=target.end() && t->second.starts_with(f.second);
    });
}
static void writeSd(const string& path,const string& data) {
    ofstream output(path,ios::binary|ios::trunc);
    output.write(data.data(),streamsize(data.size()));
    output.close();
    require(bool(output),"SD nicht beschreibbar");
}
static string syncTitle(AccountUid uid,const string& title,const string& endpoint,const string& marker) {
    u64 id=stoull(title,nullptr,16);
    Mounted save;
    Files local;
    if(save.open(uid,id)) local=snapshot();
    // Kept on the SD card while an empty slot is being filled, so a power cut can be told from progress.
    const string pending=marker+".teil";
    bool fill=local.empty() || unfinished(local,pending);
    string body=fill ? "EMPTY" : encode(local);
    string answer=request(endpoint,body);
    if(answer=="REVIEW") return "Konflikt - Stand bleibt erhalten";
    if(answer=="STORED") return "OLED gesichert, Switch 2 ausstehend";
    if(answer!="EQUAL") {
        Files next=decode(answer);
        if(!fill) {
            string known(32,0);
            ifstream file(marker,ios::binary);
            require(file.read(known.data(),32) && known==hashOf(body),"Lokale Aenderungen - Abbruch");
        }
        if(!save.active) {
            createAccountSave(uid,id);
            require(save.open(uid,id),"Speicher fehlt");
        }
        if(fill) writeSd(pending,answer);
        applySnapshot(local,next,fill ? stepBlocks(id) : 0);
        body=encode(snapshot());
        require(request(endpoint,body)=="EQUAL","Gespeichert - Abgleich wiederholen");
    } else require(!fill,"Unerwartete Antwort");
    writeSd(marker,hashOf(body));
    remove(pending.c_str());
    return answer=="EQUAL" ? "Synchronisiert" : "Uebernommen und geprueft";
}
struct Profile { string name, uid; };
// Editors on Windows like to add a BOM, CRLF or stray blanks: accept them instead of failing.
static string clean(string s) {
    if(s.starts_with("\xEF\xBB\xBF")) s.erase(0,3);
    while(!s.empty() && (s.back()=='\r' || s.back()==' ' || s.back()=='\t')) s.pop_back();
    while(!s.empty() && (s.front()==' ' || s.front()=='\t')) s.erase(0,1);
    return s;
}
static string lowered(string s) {
    transform(s.begin(),s.end(),s.begin(),[](unsigned char c){return char(tolower(c));});
    return s;
}
// Lines "profil=<Benutzer-ID> <Profilname>", as in the background service's config.ini.
static bool isProfile(const string& line) {
    size_t eq=line.find('=');
    return eq!=string::npos && line[0]!='#' && line[0]!=';' && lowered(clean(line.substr(0,eq)))=="profil";
}
static void addProfile(vector<Profile>& list,const string& line,const string& where) {
    string value=clean(line.substr(line.find('=')+1));
    size_t gap=value.find_first_of(" \t");
    Profile p{gap==string::npos ? "" : clean(value.substr(gap+1)),lowered(value.substr(0,gap))};
    bool same=false,clash=false;
    for(const auto& q:list) {
        same=same || (q.uid==p.uid && q.name==p.name);
        clash=clash || q.uid==p.uid || q.name==p.name;
    }
    if(!validHex(p.uid,32) || p.name.empty() || p.name.size()>32)
        printf("%s: profil=<Benutzer-ID> <Profilname> erwartet - uebersprungen\n",where.c_str());
    else if(clash && !same)
        printf("%s: %s passt nicht zu einem anderen Profil - uebersprungen\n",where.c_str(),p.name.c_str());
    else if(!same) list.push_back(p);
}
// Further persons: profil= lines in config.txt and in the background service's config.ini. The app syncs
// them all in one run, so nobody has to edit config.txt to switch persons.
static vector<Profile> profiles(const Profile& first,const vector<string>& extra) {
    vector<Profile> list{first};
    for(size_t i=0;i<extra.size();i++) addProfile(list,extra[i],"config.txt Zeile "+to_string(i+4));
    ifstream ini(home+"sysmodule/config.ini");
    string line;
    for(int number=1;getline(ini,line);number++) {
        line=clean(line);
        if(isProfile(line)) addProfile(list,line,"sysmodule/config.ini Zeile "+to_string(number));
    }
    return list;
}
// A game this person has not played on the Switch 2 yet. Only an existing OLED save goes up; the server
// keeps it until its profile sync has created the Switch 2 folder. Empty: nothing on the OLED either.
static string firstCopy(AccountUid uid,const string& title,const string& endpoint,const string& marker) {
    require(!ifstream(marker+".teil"),"Angefangene Uebernahme - uebersprungen");
    Mounted save;
    Files local;
    if(save.open(uid,stoull(title,nullptr,16))) local=snapshot();
    if(local.empty()) return "";
    string body=encode(local);
    require(request(endpoint,body)=="STORED","Unerwartete Antwort");
    writeSd(marker,hashOf(body));
    return "OLED gesichert, Switch 2 ausstehend";
}
// False once the user closes the app.
static bool syncProfile(const string& url,const Profile& p,const map<string,bool>& installed) {
    AccountUid users[ACC_USER_LIST_SIZE]{},uid{};
    s32 count=0;
    require(R_SUCCEEDED(accountListAllUsers(users,ACC_USER_LIST_SIZE,&count)),"Konten nicht lesbar");
    int found=0;
    for(int i=0;i<count;i++) {
        AccountProfile profile{};
        AccountProfileBase base{};
        require(R_SUCCEEDED(accountGetProfile(&profile,users[i])),"Konto nicht lesbar");
        Result rc=accountProfileGet(&profile,nullptr,&base);
        accountProfileClose(&profile);
        require(R_SUCCEEDED(rc),"Profil nicht lesbar");
        if(string(base.nickname,find(begin(base.nickname),end(base.nickname),'\0'))==p.name) {
            uid=users[i]; found++;
        }
    }
    require(found==1,"OLED-Profil fehlt oder ist nicht eindeutig");
    char* escaped=curl_easy_escape(nullptr,p.name.c_str(),int(p.name.size()));
    require(escaped,"Profilname ungueltig");
    string route=url+"/users/"+escaped+"/keeper/"+p.uid;
    curl_free(escaped);
    char id[40];
    snprintf(id,sizeof(id),"%016llx%016llx",(unsigned long long)uid.uid[0],(unsigned long long)uid.uid[1]);
    istringstream list(request(route));
    string line;
    int total=0,offered=0;
    while(getline(list,line)) {
        bool first=line.ends_with(" first");
        string title=line.substr(0,first ? line.size()-6 : line.size());
        require(validHex(title,16),"Serverantwort ungueltig");
        offered+=!first;
        if(!installed.count(title)) continue;
        if(!appletMainLoop()) return false;
        const string marker=home+id+"-"+p.uid+"-"+title+".sha";
        if(first) {
            string result;
            try { result=firstCopy(uid,title,route+"/"+title,marker); } catch(const exception& e) {result=e.what();}
            if(!result.empty()) printf("%s ... %s\n",title.c_str(),result.c_str());
            consoleUpdate(nullptr);
            continue;
        }
        total++;
        printf("%s ... ",title.c_str());
        consoleUpdate(nullptr);
        try {
            auto result=syncTitle(uid,title,route+"/"+title,marker);
            printf("%s\n",result.c_str());
        } catch(const exception& e) {printf("%s\n",e.what());}
        consoleUpdate(nullptr);
    }
    printf("Verbindung ok. Server bietet %d Spiele fuer diese Benutzer-ID an, %d davon auf der OLED installiert.\n",
        offered,total);
    if(!offered)
        printf("  -> Benutzer-ID und letzte NX2-Flow-Sicherung pruefen.\n");
    return true;
}
static void run() {
    bool running=true;
    require(R_SUCCEEDED(nsIsAnyApplicationRunning(&running)) && !running,"Alle Spiele schliessen und aus dem Album starten");
    ifstream cfg(home+"config.txt");
    require(bool(cfg),"config.txt fehlt in sdmc:/switch/Savekeeper/");
    string url,player,uidHex;
    auto readLine=[&](string& s,bool needed){
        if(!getline(cfg,s)) {require(!needed,"config.txt unvollstaendig (3 Zeilen noetig)"); s.clear(); return;}
        s=clean(s);
    };
    readLine(url,true); readLine(player,true); readLine(uidHex,true);
    // Line 4 is the optional password. profil= lines from there on add persons, anything else is ignored.
    vector<string> extra;
    string line;
    for(int number=4; getline(cfg,line); number++) {
        line=clean(line);
        if(isProfile(line)) extra.push_back(line);
        else if(number==4) password=line;
    }
    while(url.ends_with('/')) url.pop_back();
    uidHex=lowered(uidHex);
    require(url.starts_with("http://"),"config.txt Zeile 1: Adresse muss mit http:// beginnen");
    require(!player.empty(),"config.txt Zeile 2: OLED-Profilname fehlt");
    require(validHex(uidHex,32),"config.txt Zeile 3: Benutzer-ID braucht 32 Zeichen 0-9/a-f");
    serverHost=url.substr(7,url.find_first_of(":/",7)-7);
    printf("Server:  %s\nKonsole: %s\n\n",url.c_str(),
        consoleIp.empty() ? "keine IP-Adresse - WLAN/Flugmodus pruefen" : consoleIp.c_str());
    printf("Suche installierte Spiele ...\n");
    consoleUpdate(nullptr);
    map<string,bool> installed;
    s32 offset=0;
    while(true) {
        NsApplicationRecord apps[32]{};
        s32 n=0;
        require(R_SUCCEEDED(nsListApplicationRecord(apps,32,offset,&n)),"Spiele nicht lesbar");
        if(!n) break;
        offset+=n;
        for(int i=0;i<n;i++) {
            char hex[17];
            snprintf(hex,sizeof(hex),"%016llx",(unsigned long long)apps[i].application_id);
            installed[hex]=true;
        }
    }
    // Every person for himself: a missing profile does not stop the others.
    for(const auto& p:profiles({player,uidHex},extra)) {
        printf("\n--- %s ---\n",p.name.c_str());
        consoleUpdate(nullptr);
        try {
            if(!syncProfile(url,p,installed)) return;
        } catch(const exception& e) {printf("%s: %s\n",p.name.c_str(),e.what());}
        consoleUpdate(nullptr);
    }
}
static string currentIp() {
    // Same source as gethostid(): the address in network byte order, 0 without a connection.
    u32 ip=0;
    if(R_FAILED(nifmGetCurrentIpAddress(&ip)) || !ip) return "";
    char text[16];
    snprintf(text,sizeof(text),"%u.%u.%u.%u",ip&0xff,(ip>>8)&0xff,(ip>>16)&0xff,ip>>24);
    return text;
}
int main() {
    consoleInit(nullptr);
    padConfigureInput(1,HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeDefault(&pad);
    printf("Savekeeper OLED 0.3.4\n\n");
    if(R_SUCCEEDED(nifmInitialize(NifmServiceType_User))) {
        consoleIp=currentIp();
        nifmExit();
    }
    bool sockets=R_SUCCEEDED(socketInitializeDefault());
    bool accounts=R_SUCCEEDED(accountInitialize(AccountServiceType_Administrator));
    bool ns=R_SUCCEEDED(nsInitialize());
    bool curl=sockets && curl_global_init(CURL_GLOBAL_DEFAULT)==CURLE_OK;
    try {
        require(accounts && ns && curl,"Systemdienste nicht verfuegbar");
        run();
    } catch(const exception& e) {printf("Stopp: %s\n",e.what());}
    printf("\n+ Beenden\n");
    while(appletMainLoop()) {
        padUpdate(&pad);
        if(padGetButtonsDown(&pad)&HidNpadButton_Plus) break;
        consoleUpdate(nullptr);
    }
    if(curl) curl_global_cleanup();
    if(ns) nsExit();
    if(accounts) accountExit();
    if(sockets) socketExit();
    consoleExit(nullptr);
    return 0;
}
