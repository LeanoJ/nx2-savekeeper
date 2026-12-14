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
const string root = "save:/";
const string home = "sdmc:/switch/Savekeeper/";
static void require(bool ok, const char* error) {
    if (!ok) throw runtime_error(error);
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
    list=curl_slist_append(list,"Content-Type: application/octet-stream");
    list=curl_slist_append(list,"Expect:");
    unique_ptr<curl_slist,decltype(&curl_slist_free_all)> headers(list,curl_slist_free_all);
    string result;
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
    require(curl_easy_perform(h)==CURLE_OK,"Netzwerkfehler");
    long status=0;
    curl_easy_getinfo(h,CURLINFO_RESPONSE_CODE,&status);
    if (status!=200) throw runtime_error("HTTP "+to_string(status)+" - Server und Profil pruefen");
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
static void createAccountSave(AccountUid uid,u64 id) {
    auto data=make_unique<NsApplicationControlData>();
    size_t size=0;
    require(R_SUCCEEDED(nsGetApplicationControlData(NsApplicationControlSource_Storage,id,data.get(),sizeof(*data),&size))
        && size>=sizeof(data->nacp),"Spieldaten fehlen");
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
static void applySnapshot(const Files& before,const Files& next) {
    if(!before.empty()) {
        require(next.size()==before.size(),"Geaenderte Dateiliste");
        for(const auto& [p,b]:before)
            require(next.count(p) && next.at(p).size()*2>=b.size(),"Dateien pruefen");
    }
    require(snapshot()==before,"Lokaler Stand geaendert");
    // All writes share one save transaction. Never delete or commit an intermediate state.
    for(const auto& [p,b]:next) {
        if(before.count(p) && before.at(p)==b) continue;
        for(size_t i=0;(i=p.find('/',i))!=string::npos;i++)
            require(!mkdir((root+p.substr(0,i)).c_str(),0777) || errno==EEXIST,"Ordner nicht erstellt");
        ofstream file(root+p,ios::binary|ios::trunc);
        file.write(b.data(),b.size());
        file.close();
        require(bool(file),"Schreibfehler");
    }
    require(snapshot()==next,"Kontrolle fehlgeschlagen");
    require(R_SUCCEEDED(fsdevCommitDevice("save")),"Speichern fehlgeschlagen");
}
static string syncTitle(AccountUid uid,const string& title,const string& endpoint,const string& marker) {
    u64 id=stoull(title,nullptr,16);
    Mounted save;
    Files local;
    if(save.open(uid,id)) local=snapshot();
    string body=local.empty() ? "EMPTY" : encode(local);
    string answer=request(endpoint,body);
    if(answer=="REVIEW") return "Konflikt - Stand bleibt erhalten";
    if(answer=="STORED") return "OLED gesichert, Switch 2 ausstehend";
    if(answer!="EQUAL") {
        Files next=decode(answer);
        if(!local.empty()) {
            string known(32,0);
            ifstream file(marker,ios::binary);
            require(file.read(known.data(),32) && known==hashOf(body),"Lokale Aenderungen - Abbruch");
        }
        if(!save.active) {
            createAccountSave(uid,id);
            require(save.open(uid,id),"Speicher fehlt");
        }
        applySnapshot(local,next);
        body=encode(snapshot());
        require(request(endpoint,body)=="EQUAL","Gespeichert - Abgleich wiederholen");
    } else require(!local.empty(),"Unerwartete Antwort");
    ofstream output(marker,ios::binary|ios::trunc);
    output.write(hashOf(body).data(),32);
    output.close();
    require(bool(output),"SD nicht beschreibbar");
    return answer=="EQUAL" ? "Synchronisiert" : "Uebernommen und geprueft";
}
static void run() {
    bool running=true;
    require(R_SUCCEEDED(nsIsAnyApplicationRunning(&running)) && !running,"Alle Spiele schliessen und aus dem Album starten");
    ifstream cfg(home+"config.txt");
    string url,player,uidHex;
    auto readLine=[&](string& s){
        require(bool(getline(cfg,s)),"config.txt fehlt oder unvollstaendig");
        if(s.ends_with('\r')) s.pop_back();
    };
    readLine(url); readLine(player); readLine(uidHex);
    require(url.starts_with("http://") && !url.ends_with('/') && !player.empty() && validHex(uidHex,32),"Konfiguration pruefen");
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
        if(string(base.nickname,find(begin(base.nickname),end(base.nickname),'\0'))==player) {
            uid=users[i]; found++;
        }
    }
    require(found==1,"OLED-Profil fehlt oder ist nicht eindeutig");
    char* escaped=curl_easy_escape(nullptr,player.c_str(),int(player.size()));
    require(escaped,"Profilname ungueltig");
    string route=url+"/users/"+escaped+"/keeper/"+uidHex;
    curl_free(escaped);
    printf("Profil %s - suche installierte Spiele ...\n",player.c_str());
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
    istringstream list(request(route));
    string title;
    int total=0;
    while(getline(list,title)) {
        require(validHex(title,16),"Serverantwort ungueltig");
        if(!installed.count(title)) continue;
        if(!appletMainLoop()) return;
        total++;
        printf("%s ... ",title.c_str());
        consoleUpdate(nullptr);
        char id[40];
        snprintf(id,sizeof(id),"%016llx%016llx",(unsigned long long)uid.uid[0],(unsigned long long)uid.uid[1]);
        try {
            auto result=syncTitle(uid,title,route+"/"+title,home+id+"-"+uidHex+"-"+title+".sha");
            printf("%s\n",result.c_str());
        } catch(const exception& e) {printf("%s\n",e.what());}
        consoleUpdate(nullptr);
    }
    printf("\n%d installierte Spiele mit passendem Speicherplatz.\n",total);
}
int main() {
    consoleInit(nullptr);
    padConfigureInput(1,HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeDefault(&pad);
    printf("Savekeeper OLED 0.3.1\n\n");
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
