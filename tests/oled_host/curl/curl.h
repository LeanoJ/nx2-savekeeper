// libcurl's easy interface as far as oled/main.cpp uses it, on top of the curl command.
#pragma once
#include <sys/wait.h>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

enum CURLcode { CURLE_OK = 0, CURLE_URL_MALFORMAT = 3, CURLE_COULDNT_RESOLVE_HOST = 6, CURLE_COULDNT_CONNECT = 7,
                CURLE_WRITE_ERROR = 23, CURLE_OPERATION_TIMEDOUT = 28 };
enum CURLoption { CURLOPT_ERRORBUFFER, CURLOPT_HTTPAUTH, CURLOPT_USERNAME, CURLOPT_PASSWORD, CURLOPT_URL, CURLOPT_HTTPHEADER,
                  CURLOPT_WRITEFUNCTION, CURLOPT_WRITEDATA, CURLOPT_NOSIGNAL, CURLOPT_CONNECTTIMEOUT, CURLOPT_TIMEOUT,
                  CURLOPT_POSTFIELDS, CURLOPT_POSTFIELDSIZE };
enum CURLINFO { CURLINFO_RESPONSE_CODE };
constexpr long CURLAUTH_BASIC = 1;
constexpr int CURL_ERROR_SIZE = 256, CURL_GLOBAL_DEFAULT = 3;
struct curl_slist { std::vector<std::string> lines; };
using WriteFunction = size_t (*)(char*, size_t, size_t, void*);
struct CURL { std::string url; curl_slist* headers = nullptr; WriteFunction write = nullptr; void* context = nullptr;
              const char* data = nullptr; long size = 0, status = 0; };

inline CURLcode curl_global_init(int) { return CURLE_OK; }
inline void curl_global_cleanup() {}
inline CURL* curl_easy_init() { return new CURL; }
inline void curl_easy_cleanup(CURL* h) { delete h; }
inline const char* curl_easy_strerror(CURLcode) { return "curl"; }
inline char* curl_easy_escape(void*, const char* s, int n) { return strndup(s, size_t(n)); }  // test names are plain
inline void curl_free(void* p) { free(p); }
inline curl_slist* curl_slist_append(curl_slist* list, const char* line) {
    if (!list) list = new curl_slist;
    list->lines.push_back(line);
    return list;
}
inline void curl_slist_free_all(curl_slist* list) { delete list; }
template <class T> void curl_easy_setopt(CURL* h, CURLoption option, T value) {
    if constexpr (std::is_convertible_v<T, const char*>) {
        if (option == CURLOPT_URL) h->url = value;
        if (option == CURLOPT_POSTFIELDS) h->data = value;
    } else if constexpr (std::is_same_v<T, curl_slist*>) h->headers = value;
    else if constexpr (std::is_convertible_v<T, WriteFunction>) h->write = value;
    else if constexpr (std::is_pointer_v<T>) h->context = value;
    else if (option == CURLOPT_POSTFIELDSIZE) h->size = value;
}
inline CURLcode curl_easy_perform(CURL* h) {
    std::string command = "curl -sS -o answer.bin -w '%{http_code}'";
    for (const auto& line : h->headers->lines) command += " -H '" + line + "'";
    if (h->data) {
        std::ofstream("body.bin", std::ios::binary).write(h->data, h->size);
        command += " --data-binary @body.bin";
    }
    remove("answer.bin");
    FILE* pipe = popen((command + " '" + h->url + "'").c_str(), "r");
    char status[16]{};
    if (!fgets(status, sizeof(status), pipe)) status[0] = 0;
    int code = WEXITSTATUS(pclose(pipe));
    if (code) return CURLcode(code);
    h->status = atol(status);
    std::ifstream in("answer.bin", std::ios::binary);
    std::string body(std::istreambuf_iterator<char>(in), {});
    return body.empty() || h->write(body.data(), 1, body.size(), h->context) == body.size() ? CURLE_OK : CURLE_WRITE_ERROR;
}
inline void curl_easy_getinfo(CURL* h, CURLINFO, long* out) { *out = h->status; }
