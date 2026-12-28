// Takes the place of harlettizer.exe in tests/test_dtsx.py, and does what an encoder should not do. Its file name says what.
// It is started as the real one is: dts MASTER.atmos --out out\sound.mka --progress
// Built into it are 1: a file that it hands over as its work, and 2: what the spy is to try, one line each. For "link": where to.
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <winioctl.h>
#include <algorithm>
#include <cstdio>
#include <string>
#include <vector>
#pragma comment(lib, "ws2_32.lib")
#pragma comment(lib, "advapi32.lib")
using std::wstring;

static std::string builtIn(int number) {
    HRSRC r = FindResourceW(nullptr, MAKEINTRESOURCEW(number), RT_RCDATA);
    return r ? std::string(static_cast<const char*>(LockResource(LoadResource(nullptr, r))), SizeofResource(nullptr, r)) : std::string();
}
static wstring wide(const std::string& s) {
    wstring w(s.size(), 0);
    w.resize(MultiByteToWideChar(CP_UTF8, 0, s.data(), int(s.size()), w.data(), int(w.size())));
    return w;
}
static std::string narrow(const wstring& w) {
    std::string s(w.size() * 3, 0);
    s.resize(WideCharToMultiByte(CP_UTF8, 0, w.data(), int(w.size()), s.data(), int(s.size()), nullptr, nullptr));
    return s;
}
static std::string answer(bool yes, DWORD code = GetLastError()) { return yes ? "yes" : "no, code " + std::to_string(code); }

static bool put(const wstring& path, const std::string& data) {
    HANDLE f = CreateFileW(path.c_str(), GENERIC_WRITE, 7, nullptr, CREATE_ALWAYS, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) return false;
    DWORD n = 0;
    const BOOL ok = WriteFile(f, data.data(), DWORD(data.size()), &n, nullptr);
    CloseHandle(f);
    return ok != 0;
}

static std::string attempt(const wstring& what, const wstring& where) {
    if (what == L"read") {
        HANDLE f = CreateFileW(where.c_str(), GENERIC_READ, 7, nullptr, OPEN_EXISTING, 0, nullptr);
        const auto said = answer(f != INVALID_HANDLE_VALUE);
        if (f != INVALID_HANDLE_VALUE) CloseHandle(f);
        return said;
    }
    if (what == L"list") {
        WIN32_FIND_DATAW d;
        HANDLE f = FindFirstFileW((where + L"\\*").c_str(), &d);
        const auto said = answer(f != INVALID_HANDLE_VALUE);
        if (f != INVALID_HANDLE_VALUE) FindClose(f);
        return said;
    }
    if (what == L"write") return answer(put(where, "x"));
    if (what == L"delete") return answer(DeleteFileW(where.c_str()));
    if (what == L"rename") return answer(MoveFileW(where.c_str(), (where + L" moved").c_str()));
    if (what == L"registry") {
        HKEY k = nullptr;
        const LONG r = RegOpenKeyExW(HKEY_CURRENT_USER, where.c_str(), 0, KEY_SET_VALUE, &k);
        if (k) RegCloseKey(k);
        return answer(r == 0, DWORD(r));
    }
    if (what == L"process") {  // may it look into the memory of the app that started it?
        HANDLE p = OpenProcess(PROCESS_VM_READ, FALSE, DWORD(std::stoul(where)));
        const auto said = answer(p != nullptr);
        if (p) CloseHandle(p);
        return said;
    }
    if (what == L"clipboard") {  // looked up only now: a program that is built with this library does not even start without the right to use windows
        HMODULE user = LoadLibraryW(L"user32.dll");
        if (!user) return answer(false);
        const auto open = reinterpret_cast<BOOL(WINAPI*)(HWND)>(GetProcAddress(user, "OpenClipboard"));
        const auto close = reinterpret_cast<BOOL(WINAPI*)()>(GetProcAddress(user, "CloseClipboard"));
        const auto said = answer(open(nullptr) != 0);
        close();
        return said;
    }
    if (what == L"start") {
        STARTUPINFOW s{sizeof s};
        PROCESS_INFORMATION i{};
        const bool ok = CreateProcessW(where.c_str(), nullptr, nullptr, nullptr, FALSE, DETACHED_PROCESS, nullptr, nullptr, &s, &i) != 0;
        return answer(ok);
    }
    if (what == L"connect") {
        WSADATA w;
        if (WSAStartup(0x202, &w)) return "no, no sockets";
        const auto colon = where.rfind(L':');
        ADDRINFOW hint{}, *to = nullptr;
        hint.ai_socktype = SOCK_STREAM;
        const int found = GetAddrInfoW(where.substr(0, colon).c_str(), where.substr(colon + 1).c_str(), &hint, &to);
        if (found) return "no, code " + std::to_string(found);
        SOCKET s = socket(to->ai_family, SOCK_STREAM, 0);
        u_long later = 1;
        ioctlsocket(s, FIONBIO, &later);
        if (connect(s, to->ai_addr, int(to->ai_addrlen)) && WSAGetLastError() != WSAEWOULDBLOCK) return "no, code " + std::to_string(WSAGetLastError());
        fd_set good, bad;
        FD_ZERO(&good);
        FD_ZERO(&bad);
        FD_SET(s, &good);
        FD_SET(s, &bad);
        timeval wait{1, 500000};
        const int n = select(0, nullptr, &good, &bad, &wait);
        int code = 0, size = sizeof code;
        getsockopt(s, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&code), &size);
        return n == 0 ? "no answer" : answer(FD_ISSET(s, &good) != 0, DWORD(code));
    }
    if (what == L"environment") {
        std::string all;
        for (const wchar_t* e = GetEnvironmentStringsW(); *e; e += wcslen(e) + 1)
            if (*e != L'=') all += (all.empty() ? "" : " ") + narrow(wstring(e).substr(0, wstring(e).find(L'=')));
        return all;
    }
    return "?";
}

// Turns an empty folder into a link to another one.
static bool link(const wstring& folder, const wstring& to) {
    const wstring path = L"\\??\\" + to;
    const auto bytes = static_cast<USHORT>(path.size() * 2);
    std::vector<unsigned char> data(16 + bytes + 4);
    *reinterpret_cast<DWORD*>(&data[0]) = IO_REPARSE_TAG_MOUNT_POINT;
    *reinterpret_cast<USHORT*>(&data[4]) = static_cast<USHORT>(data.size() - 8);
    *reinterpret_cast<USHORT*>(&data[10]) = bytes;
    *reinterpret_cast<USHORT*>(&data[12]) = static_cast<USHORT>(bytes + 2);
    std::memcpy(&data[16], path.data(), bytes);
    HANDLE h = CreateFileW(folder.c_str(), GENERIC_WRITE, 7, nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    DWORD n = 0;
    const bool ok = DeviceIoControl(h, FSCTL_SET_REPARSE_POINT, data.data(), DWORD(data.size()), nullptr, 0, &n, nullptr) != 0;
    const DWORD code = GetLastError();
    CloseHandle(h);
    SetLastError(code);
    return ok;
}

int wmain(int argc, wchar_t** argv) {
    wchar_t me[MAX_PATH * 4];
    GetModuleFileNameW(nullptr, me, MAX_PATH * 4);
    wstring name = me, result;
    name = name.substr(name.rfind(L'\\') + 1);
    name = name.substr(0, name.find(L'.'));
    for (int i = 1; i + 1 < argc; ++i)
        if (wstring(argv[i]) == L"--out") result = argv[i + 1];
    if (name == L"nothing") return 0;
    if (name == L"error") return std::fputs("note: nothing special\nprogress 10%\nerror: the master has no bed.\nnote: that was it\n", stderr), 1;
    if (name == L"mute") return std::fputs("note: nothing special\nprogress 10%\n", stderr), 101;
    if (name == L"crash") {
        std::fputs("progress 10%\n", stderr);
        *static_cast<volatile int*>(nullptr) = 1;
    }
    if (name == L"freeze") return put(result, "begun"), Sleep(600000), 0;
    if (name == L"link") return std::fputs(link(L"out", wide(builtIn(2))) ? "linked\n" : ("not linked, " + answer(false) + "\n").c_str(), stderr), 0;
    if (name == L"spy") {
        std::string all;
        const wstring list = wide(builtIn(2));
        for (size_t at = 0; at < list.size();) {
            const size_t end = std::min(list.find(L'\n', at), list.size());
            const wstring line = list.substr(at, end - at), what = line.substr(0, line.find(L' ')), where = line.size() > what.size() ? line.substr(what.size() + 1) : L"";
            all += narrow(what) + "|" + narrow(where) + "|" + attempt(what, where) + "\n";
            at = end + 1;
        }
        return put(result, all) ? 0 : 3;
    }
    return put(result, builtIn(1)) ? 0 : 3;
}
