/* Plugin súborového systému pre Total Commander (WFX).
 *
 * Nič neprenáša a nepozná žiadne kľúče: všetko robí bežiaca appka, plugin sa jej len pýta cez pomenovanú rúru.
 * Popis rámcov je vo wifishare/commander.py. Zostavenie: totalcmd/build.ps1 */
#define UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

/* ---------- rozhranie Total Commandera ---------- */
enum { FILE_OK, FILE_EXISTS_, FILE_NOTFOUND, FILE_READERROR, FILE_WRITEERROR, FILE_USERABORT, FILE_NOTSUPPORTED };
enum { EXEC_YOURSELF = -1, EXEC_OK = 0, EXEC_ERROR = 1 };
enum { COPY_OVERWRITE = 1, COPY_MOVE = 4 };
enum { BITMAP_NONE = 0, BITMAP_EXTRACTED = 1 };
enum { MSG_IMPORTANTERROR = 6, RT_MSGOK = 8 };
enum { DEFAULT_ICON = 0, EXTRACTED_ICON = 1, SMALL_ICON = 1 };
enum { BG_DOWNLOAD = 1, BG_UPLOAD = 2 };

typedef struct { DWORD SizeLow, SizeHigh; FILETIME LastWriteTime; int Attr; } RemoteInfo;
typedef int(__stdcall *ProgressProc)(int nr, WCHAR *source, WCHAR *target, int percent);
typedef void(__stdcall *LogProc)(int nr, int type, WCHAR *text);
typedef BOOL(__stdcall *RequestProc)(int nr, int type, WCHAR *title, WCHAR *text, WCHAR *returned, int max);

static const WCHAR TITLE[] = L"Patrik's WiFi Share";
static int plugin;
static ProgressProc progress;
static LogProc logger;
static RequestProc request;
static CRITICAL_SECTION guard;
static DWORD main_thread;
static HINSTANCE module;

/* ---------- rúra ---------- */
#define IDLE 4
static HANDLE idle[IDLE];
static int idle_count;

typedef struct { WCHAR *text; size_t len; } Frame;          /* texty za sebou, posledný znak je vždy nula */

static PSID own_sid(void) {
    static BYTE buf[256];
    static LONG ready;
    if (!ready) {
        HANDLE token;
        DWORD n;
        BOOL ok = FALSE;
        EnterCriticalSection(&guard);
        if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
            ok = GetTokenInformation(token, TokenUser, buf, sizeof buf, &n);
            CloseHandle(token);
        }
        LeaveCriticalSection(&guard);
        if (!ok) return NULL;
        InterlockedExchange(&ready, 1);
    }
    return ((TOKEN_USER *)buf)->User.Sid;
}

/* Rúru s rovnakým menom by mohol otvoriť aj program iného používateľa. Vlastníka si však nevymyslí. */
static BOOL is_ours(HANDLE h) {
    PSID owner = NULL, me = own_sid();
    PSECURITY_DESCRIPTOR sd = NULL;
    BOOL ok = me && GetSecurityInfo(h, SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION, &owner, NULL, NULL, NULL, &sd) == ERROR_SUCCESS
              && owner && EqualSid(owner, me);
    if (sd) LocalFree(sd);
    return ok;
}

static HANDLE pipe_open(void) {
    WCHAR name[320] = L"\\\\.\\pipe\\", *sid;
    size_t at = wcslen(name);
    DWORD n = GetEnvironmentVariableW(L"WIFISHARE_PIPE", name + at, 200);
    if (!n || n >= 200) {
        PSID me = own_sid();
        if (!me || !ConvertSidToStringSidW(me, &sid)) return INVALID_HANDLE_VALUE;
        wcscpy(name + at, L"WiFiShare-");
        wcsncat(name, sid, 200);
        LocalFree(sid);
    }
    for (int i = 0; i < 5; i++) {
        HANDLE h = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, NULL);
        if (h != INVALID_HANDLE_VALUE) {
            if (is_ours(h)) return h;
            CloseHandle(h);
            return INVALID_HANDLE_VALUE;
        }
        if (GetLastError() != ERROR_PIPE_BUSY) return h;
        WaitNamedPipeW(name, 1000);
    }
    return INVALID_HANDLE_VALUE;
}

static HANDLE pipe_take(BOOL *used) {
    HANDLE h = INVALID_HANDLE_VALUE;
    EnterCriticalSection(&guard);
    if (idle_count) h = idle[--idle_count];
    LeaveCriticalSection(&guard);
    *used = h != INVALID_HANDLE_VALUE;
    return *used ? h : pipe_open();
}

static void pipe_give(HANDLE h) {
    EnterCriticalSection(&guard);
    if (idle_count < IDLE) { idle[idle_count++] = h; h = INVALID_HANDLE_VALUE; }
    LeaveCriticalSection(&guard);
    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
}

static BOOL write_all(HANDLE h, const void *data, DWORD size) {
    DWORD n;
    return WriteFile(h, data, size, &n, NULL) && n == size;
}

static BOOL read_all(HANDLE h, void *data, DWORD size) {
    BYTE *p = data;
    DWORD n;
    while (size) {
        if (!ReadFile(h, p, size < 65536 ? size : 65536, &n, NULL) || !n) return FALSE;
        p += n;
        size -= n;
    }
    return TRUE;
}

static BYTE *read_frame(HANDLE h, DWORD *size) {
    BYTE *p;
    if (!read_all(h, size, 4) || !*size || *size > 256u << 20 || !(p = malloc(*size))) return NULL;
    if (read_all(h, p, *size)) return p;
    free(p);
    return NULL;
}

static BOOL read_text(HANDLE h, Frame *f) {
    DWORD size;
    f->text = (WCHAR *)read_frame(h, &size);
    if (!f->text) return FALSE;
    f->len = size / 2;
    if (!(size % 2) && f->len && !f->text[f->len - 1]) return TRUE;
    free(f->text);
    f->text = NULL;
    return FALSE;
}

/* Ďalší text rámca; za koncom vracia prázdny. */
static const WCHAR *next(const Frame *f, size_t *at) {
    const WCHAR *s = f->text + *at;
    if (*at >= f->len) return L"";
    *at += wcslen(s) + 1;
    return s;
}

/* ---------- otázka appke ---------- */
typedef struct {
    HANDLE pipe;
    Frame answer;
    size_t at;                                      /* prvá hodnota za „ok“ alebo kód chyby */
    BOOL ok, aborted;
} Reply;

static void done(Reply *r) {
    free(r->answer.text);
    if (r->pipe != INVALID_HANDLE_VALUE) pipe_give(r->pipe);
}

static void broken(Reply *r) {
    if (r->pipe != INVALID_HANDLE_VALUE) CloseHandle(r->pipe);
    r->pipe = INVALID_HANDLE_VALUE;
}

/* Jazyk si používateľ vyberá v appke, tu sa len prečíta z jej nastavení: 0 slovenčina, 1 angličtina, 2 čeština. Predvolená je angličtina.
 * Zapísaný je hneď na začiatku súboru a úvodzovka v cudzom texte je v JSON vždy za spätnou lomkou, nedá sa teda pomýliť. */
static int language(void) {
    WCHAR path[MAX_PATH + 40];
    char text[2049], *at;
    DWORD got = 0, n = GetEnvironmentVariableW(L"WIFISHARE_HOME", path, MAX_PATH);
    if (!n) {
        n = GetEnvironmentVariableW(L"APPDATA", path, MAX_PATH);
        if (n && n < MAX_PATH) wcscat(path, L"\\WiFiShare");
    }
    if (!n || n >= MAX_PATH) return 1;
    wcscat(path, L"\\config.json");
    HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return 1;
    if (!ReadFile(f, text, sizeof text - 1, &got, NULL)) got = 0;
    CloseHandle(f);
    text[got] = 0;
    at = strstr(text, "\"language\": \"");
    if (!at) return 1;
    at += 13;
    return !strncmp(at, "sk\"", 3) ? 0 : !strncmp(at, "cs\"", 3) ? 2 : 1;
}

/* `source` a `target` sú len pre okno s priebehom. Po návrate treba vždy zavolať done(). */
static void ask(Reply *r, WCHAR *source, WCHAR *target, const WCHAR *op, int count, const WCHAR *const *args) {
    static const WCHAR *const OFF[] = {L"Appka Patrik's WiFi Share nebeží. Spusti ju a skús to znova.", L"Patrik's WiFi Share is not running. Start it and try again.",
                                       L"Appka Patrik's WiFi Share neběží. Spusť ji a zkus to znovu."};
    static const WCHAR *const LOST[] = {L"Spojenie s appkou sa prerušilo.", L"The connection to the app was lost.", L"Spojení s appkou se přerušilo."};
    const WCHAR *all[8] = {L"1", op};
    size_t len = 0, at = 4;
    BYTE *msg;
    BOOL used, sent = FALSE;

    memset(r, 0, sizeof *r);
    r->pipe = INVALID_HANDLE_VALUE;
    for (int i = 0; i < count; i++) all[i + 2] = args[i];
    for (int i = 0; i < count + 2; i++) len += (wcslen(all[i]) + 1) * sizeof(WCHAR);
    if ((msg = malloc(len + 4))) {
        *(DWORD *)msg = (DWORD)len;
        for (int i = 0; i < count + 2; i++) {
            size_t n = (wcslen(all[i]) + 1) * sizeof(WCHAR);
            memcpy(msg + at, all[i], n);
            at += n;
        }
        /* Odložené spojenie mohlo patriť appke, ktorú medzitým reštartovali. Nedoručená otázka sa smie zopakovať. */
        do {
            r->pipe = pipe_take(&used);
            if (r->pipe == INVALID_HANDLE_VALUE) break;
            sent = write_all(r->pipe, msg, (DWORD)len + 4);
            if (!sent) broken(r);
        } while (!sent && used);
        free(msg);
    }
    while (sent && read_text(r->pipe, &r->answer)) {
        const WCHAR *first = next(&r->answer, &r->at);
        if (wcscmp(first, L"p")) {
            r->ok = !wcscmp(first, L"ok");
            return;
        }
        ULONGLONG got = _wcstoui64(next(&r->answer, &r->at), NULL, 10), size = _wcstoui64(next(&r->answer, &r->at), NULL, 10);
        free(r->answer.text);
        r->answer.text = NULL;
        r->at = 0;
        if (progress && source && progress(plugin, source, target, size ? (int)(got * 100 / size) : 0)) {
            r->aborted = TRUE;                      /* zavretím rúry appka kopírovanie zruší a uprace po ňom */
            break;
        }
    }
    broken(r);
    const WCHAR *why = (sent ? LOST : OFF)[language()];
    size_t n = 4 + wcslen(why) + 1;                  /* kód „app“, nula, text, nula */
    if ((r->answer.text = malloc(n * sizeof(WCHAR)))) {
        wcscpy(r->answer.text, L"app");
        wcscpy(r->answer.text + 4, why);
        r->answer.len = n;
    }
}

/* Vypíše dôvod do záznamu Total Commandera; `loud` ho ukáže aj v okne, ten istý najviac raz za pár sekúnd. */
static const WCHAR *explain(Reply *r, BOOL loud) {
    static WCHAR last[200];
    static ULONGLONG when;
    size_t at = r->at;
    const WCHAR *code = next(&r->answer, &at), *text = next(&r->answer, &at);
    WCHAR copy[400];
    static const WCHAR *const FAILED[] = {L"Nepodarilo sa.", L"It didn't work.", L"Nepovedlo se."};
    if (!*text) text = FAILED[language()];
    wcsncpy(copy, text, 399);
    copy[399] = 0;
    if (logger) logger(plugin, MSG_IMPORTANTERROR, copy);
    if (loud && request && GetCurrentThreadId() == main_thread) {
        ULONGLONG now = GetTickCount64();
        if (wcsncmp(last, copy, 199) || now - when > 5000) {
            request(plugin, RT_MSGOK, (WCHAR *)TITLE, copy, NULL, 0);
            wcsncpy(last, copy, 199);
            when = GetTickCount64();
        }
    }
    return code;
}

/* \Zariadenie\Priečinok -> /Zariadenie/Priečinok */
static WCHAR *slashes(const WCHAR *path) {
    WCHAR *s = _wcsdup(path);
    if (s) for (WCHAR *p = s; *p; p++) if (*p == L'\\') *p = L'/';
    return s;
}

static BOOL simple(const WCHAR *op, const WCHAR *path) {
    WCHAR *a = slashes(path);
    if (!a) return FALSE;
    const WCHAR *args[] = {a};
    Reply r;
    ask(&r, NULL, NULL, op, 1, args);
    if (!r.ok) explain(&r, TRUE);
    done(&r);
    free(a);
    return r.ok;
}

static int result(Reply *r, int other) {
    if (r->ok) return FILE_OK;
    if (r->aborted) return FILE_USERABORT;
    size_t at = r->at;
    if (!wcscmp(next(&r->answer, &at), L"exists")) return FILE_EXISTS_;
    const WCHAR *code = explain(r, FALSE);
    if (!wcscmp(code, L"notfound")) return FILE_NOTFOUND;
    if (!wcscmp(code, L"denied") || !wcscmp(code, L"unsupported")) return FILE_NOTSUPPORTED;
    return other;
}

/* ---------- zariadenia ---------- */
/* Druh zariadenia určuje jeho ikonu. Pamätá sa z posledného zoznamu zariadení. */
enum { ICON_APP = 1, ICON_PHONE = 2, ICON_COMPUTER = 3 };
static struct { WCHAR name[128]; int icon; } devices[32];
static int device_count;

static void devices_seen(const Frame *f, size_t at) {
    EnterCriticalSection(&guard);
    device_count = 0;
    while (at < f->len && device_count < 32) {
        const WCHAR *name = next(f, &at);
        next(f, &at);
        const WCHAR *kind = next(f, &at);
        if (!*name || wcslen(name) > 127) continue;
        wcscpy(devices[device_count].name, name);
        devices[device_count++].icon = !wcscmp(kind, L"android") ? ICON_PHONE : ICON_COMPUTER;
    }
    LeaveCriticalSection(&guard);
}

/* Meno zariadenia, ak cesta vedie priamo naň (\Telefón alebo \Telefón\), inak NULL. Výsledok treba uvoľniť. */
static WCHAR *device_name(const WCHAR *path) {
    path += wcsspn(path, L"\\/");
    size_t n = wcscspn(path, L"\\/");
    if (!n || n > 127 || (n == 2 && !wcsncmp(path, L"..", 2)) || path[n + wcsspn(path + n, L"\\/")]) return NULL;
    WCHAR *s = calloc(n + 1, sizeof *s);
    return s ? wmemcpy(s, path, n) : NULL;
}

static int device_icon(const WCHAR *name) {
    int icon = ICON_COMPUTER;
    EnterCriticalSection(&guard);
    for (int i = 0; i < device_count; i++) if (!wcscmp(devices[i].name, name)) icon = devices[i].icon;
    LeaveCriticalSection(&guard);
    return icon;
}

int __stdcall FsExtractCustomIconW(WCHAR *remote, int flags, HICON *icon) {
    WCHAR *name = device_name(remote);
    if (!name) return DEFAULT_ICON;                                 /* priečinky a súbory majú ikony od Total Commandera */
    int size = GetSystemMetrics(flags & SMALL_ICON ? SM_CXSMICON : SM_CXICON);
    HICON h = LoadImageW(module, MAKEINTRESOURCEW(device_icon(name)), IMAGE_ICON, size, size, LR_SHARED);
    free(name);
    if (!h) return DEFAULT_ICON;
    *icon = h;
    return EXTRACTED_ICON;
}

static BOOL copy_text(HWND window, const WCHAR *text) {
    size_t n = (wcslen(text) + 1) * sizeof(WCHAR);
    HGLOBAL mem = GlobalAlloc(GMEM_MOVEABLE, n);
    if (!mem) return FALSE;
    memcpy(GlobalLock(mem), text, n);
    GlobalUnlock(mem);
    BOOL ok = OpenClipboard(window);
    if (ok) {
        EmptyClipboard();
        ok = SetClipboardData(CF_UNICODETEXT, mem) != NULL;
        CloseClipboard();
    }
    if (!ok) GlobalFree(mem);
    return ok;
}

/* Alt+Enter na zariadení: do schránky dá tlačidlo pre hornú lištu, ktorým sa zariadenie otvára ako disk.
 * Do lišty diskov plugin nič pridať nemôže, tú si Total Commander skladá len z písmen diskov a z vlastných FTP pripojení. */
static BOOL copy_button(HWND window, const WCHAR *name) {
    WCHAR file[MAX_PATH], text[1200], said[400];
    if (!GetModuleFileNameW(module, file, MAX_PATH)) return FALSE;
    _snwprintf(text, 1199, L"TOTALCMD#BAR#DATA\r\ncd \\\\\\%ls\\%ls\\\r\n\r\n%ls,%d\r\n%ls\r\n\r\n\r\n-1\r\n", TITLE, name, file, device_icon(name) - 1, name);
    text[1199] = 0;
    BOOL ok = copy_text(window, text);
    static const WCHAR *const DONE[] = {L"Tlačidlo zariadenia %ls je v schránke.\n\nKlikni pravým tlačidlom myši na prázdne miesto v hornej lište a vyber Prilepiť.",
                                        L"The button for %ls is in the clipboard.\n\nRight-click an empty spot on the button bar and choose Paste.",
                                        L"Tlačítko zařízení %ls je ve schránce.\n\nKlikni pravým tlačítkem myši na prázdné místo v horní liště a vyber Vložit."};
    static const WCHAR *const NOT[] = {L"Tlačidlo zariadenia %ls sa nepodarilo dať do schránky.", L"The button for %ls could not be put in the clipboard.",
                                       L"Tlačítko zařízení %ls se nepodařilo dát do schránky."};
    _snwprintf(said, 399, (ok ? DONE : NOT)[language()], name);
    said[399] = 0;
    if (request) request(plugin, RT_MSGOK, (WCHAR *)TITLE, said, NULL, 0);
    return ok;
}

/* ---------- prezeranie ---------- */
typedef struct { Frame f; size_t at; BOOL root; } Find;

static BOOL fill(Find *f, WIN32_FIND_DATAW *d) {
    while (f->at < f->f.len) {
        const WCHAR *a = next(&f->f, &f->at), *b = next(&f->f, &f->at), *c = next(&f->f, &f->at), *name;
        memset(d, 0, sizeof *d);
        d->ftLastWriteTime.dwHighDateTime = 0xFFFFFFFF;             /* čas nepoznáme */
        d->ftLastWriteTime.dwLowDateTime = 0xFFFFFFFE;
        if (f->root) {
            name = a;
            d->dwFileAttributes = FILE_ATTRIBUTE_DIRECTORY;
        } else {
            name = next(&f->f, &f->at);
            if (*a == L'd') d->dwFileAttributes = FILE_ATTRIBUTE_DIRECTORY;
            else {
                ULONGLONG size = _wcstoui64(b, NULL, 10), t = (ULONGLONG)(_wcstoi64(c, NULL, 10) + 11644473600LL) * 10000000;
                d->dwFileAttributes = FILE_ATTRIBUTE_NORMAL;
                d->nFileSizeLow = (DWORD)size;
                d->nFileSizeHigh = (DWORD)(size >> 32);
                d->ftLastWriteTime.dwLowDateTime = (DWORD)t;
                d->ftLastWriteTime.dwHighDateTime = (DWORD)(t >> 32);
            }
        }
        if (!*name || wcslen(name) >= MAX_PATH || wcspbrk(name, L"\\/")) continue;
        wcscpy(d->cFileName, name);
        return TRUE;
    }
    SetLastError(ERROR_NO_MORE_FILES);
    return FALSE;
}

HANDLE __stdcall FsFindFirstW(WCHAR *path, WIN32_FIND_DATAW *d) {
    Reply r;
    WCHAR *a = slashes(path);
    Find *f = calloc(1, sizeof *f);
    if (!a || !f) { free(a); free(f); SetLastError(ERROR_NOT_ENOUGH_MEMORY); return INVALID_HANDLE_VALUE; }
    f->root = !a[wcsspn(a, L"/")];
    const WCHAR *args[] = {a};
    ask(&r, NULL, NULL, f->root ? L"devices" : L"list", f->root ? 0 : 1, args);
    if (r.ok && f->root) devices_seen(&r.answer, r.at);
    free(a);
    if (r.ok) {
        f->f = r.answer;
        f->at = r.at;
        r.answer.text = NULL;
        done(&r);
        if (fill(f, d)) return f;
        free(f->f.text);
        free(f);
        SetLastError(ERROR_NO_MORE_FILES);
        return INVALID_HANDLE_VALUE;
    }
    explain(&r, TRUE);
    done(&r);
    BOOL root = f->root;
    free(f);
    SetLastError(root ? ERROR_NO_MORE_FILES : ERROR_PATH_NOT_FOUND);
    return INVALID_HANDLE_VALUE;
}

BOOL __stdcall FsFindNextW(HANDLE h, WIN32_FIND_DATAW *d) { return fill(h, d); }

int __stdcall FsFindClose(HANDLE h) {
    Find *f = h;
    if (f && h != INVALID_HANDLE_VALUE) { free(f->f.text); free(f); }
    return 0;
}

/* ---------- zmeny ---------- */
BOOL __stdcall FsMkDirW(WCHAR *path) { return simple(L"mkdir", path); }
BOOL __stdcall FsDeleteFileW(WCHAR *path) { return simple(L"delete", path); }
BOOL __stdcall FsRemoveDirW(WCHAR *path) { return simple(L"rmdir", path); }

int __stdcall FsRenMovFileW(WCHAR *old, WCHAR *new_, BOOL move, BOOL overwrite, RemoteInfo *info) {
    (void)info;
    if (!move) return FILE_NOTSUPPORTED;
    WCHAR *a = slashes(old), *b = slashes(new_);
    int code = FILE_WRITEERROR;
    if (a && b) {
        const WCHAR *args[] = {a, b, overwrite ? L"1" : L"0"};
        Reply r;
        ask(&r, NULL, NULL, L"rename", 3, args);
        code = result(&r, FILE_WRITEERROR);
        done(&r);
    }
    free(a);
    free(b);
    return code;
}

/* ---------- kopírovanie ---------- */
int __stdcall FsGetFileW(WCHAR *remote, WCHAR *local, int flags, RemoteInfo *info) {
    (void)info;
    WCHAR *a = slashes(remote);
    if (!a) return FILE_READERROR;
    if (progress && progress(plugin, remote, local, 0)) { free(a); return FILE_USERABORT; }
    const WCHAR *args[] = {a, local, flags & COPY_OVERWRITE ? L"1" : L"0"};
    Reply r;
    ask(&r, remote, local, L"get", 3, args);
    int code = result(&r, FILE_READERROR);
    done(&r);
    free(a);
    if (code == FILE_OK) {
        if (progress) progress(plugin, remote, local, 100);
        if (flags & COPY_MOVE && !simple(L"delete", remote)) code = FILE_NOTSUPPORTED;      /* kópia ostane na oboch miestach */
    }
    return code;
}

int __stdcall FsPutFileW(WCHAR *local, WCHAR *remote, int flags) {
    WCHAR *b = slashes(remote);
    if (!b) return FILE_WRITEERROR;
    if (progress && progress(plugin, local, remote, 0)) { free(b); return FILE_USERABORT; }
    const WCHAR *args[] = {local, b, flags & COPY_OVERWRITE ? L"1" : L"0"};
    Reply r;
    ask(&r, local, remote, L"put", 3, args);
    int code = result(&r, FILE_WRITEERROR);
    done(&r);
    free(b);
    if (code == FILE_OK) {
        if (progress) progress(plugin, local, remote, 100);
        if (flags & COPY_MOVE && !DeleteFileW(local)) code = FILE_NOTSUPPORTED;
    }
    return code;
}

/* ---------- ostatné ---------- */
/* Total Commander volá FsGetPreviewBitmapW, ale len keď plugin má aj túto starú podobu. */
int __stdcall FsGetPreviewBitmap(char *remote, int width, int height, HBITMAP *bitmap) {
    (void)remote; (void)width; (void)height; (void)bitmap;
    return BITMAP_NONE;
}

int __stdcall FsExecuteFileW(HWND window, WCHAR *remote, WCHAR *verb) {
    WCHAR *name = !_wcsicmp(verb, L"properties") ? device_name(remote) : NULL;
    if (name) {
        BOOL ok = copy_button(window, name);
        free(name);
        return ok ? EXEC_OK : EXEC_ERROR;
    }
    return !_wcsicmp(verb, L"open") ? EXEC_YOURSELF : EXEC_ERROR;       /* Total Commander súbor stiahne a otvorí */
}

int __stdcall FsGetPreviewBitmapW(WCHAR *remote, int width, int height, HBITMAP *bitmap) {
    static const WCHAR *const KNOWN[] = {L"jpg", L"jpeg", L"png", L"webp", L"gif", L"bmp", L"heic", L"heif", L"avif", L"tif", L"tiff"};
    const WCHAR *dot = wcsrchr(remote, L'.');
    int code = BITMAP_NONE, longest = width < height ? width : height;
    BOOL known = FALSE;
    for (size_t i = 0; dot && i < sizeof KNOWN / sizeof *KNOWN; i++) known |= !_wcsicmp(dot + 1, KNOWN[i]);
    WCHAR *a = known && longest >= 64 ? slashes(remote) : NULL, number[16];
    if (!a) return BITMAP_NONE;
    _itow(longest, number, 10);
    const WCHAR *args[] = {a, number};
    Reply r;
    ask(&r, NULL, NULL, L"thumb", 2, args);
    if (r.ok) {
        DWORD size;
        int w = _wtoi(next(&r.answer, &r.at)), h = _wtoi(next(&r.answer, &r.at));
        BYTE *pixels = read_frame(r.pipe, &size);
        if (!pixels) broken(&r);
        else if (w > 0 && h > 0 && w <= width && h <= height && w <= 4096 && h <= 4096 && size == (DWORD)w * h * 4) {
            BITMAPINFO info = {.bmiHeader = {.biSize = sizeof(BITMAPINFOHEADER), .biWidth = w, .biHeight = -h, .biPlanes = 1, .biBitCount = 32}};
            void *bits;
            HBITMAP made = CreateDIBSection(NULL, &info, DIB_RGB_COLORS, &bits, NULL, 0);
            if (made) {
                memcpy(bits, pixels, size);
                for (DWORD i = 3; i < size; i += 4) ((BYTE *)bits)[i] = 255;            /* nula by znamenala úplne priehľadný bod */
                *bitmap = made;
                code = BITMAP_EXTRACTED;
            }
        }
        free(pixels);
    }
    done(&r);
    free(a);
    return code;
}

int __stdcall FsInitW(int nr, ProgressProc p, LogProc l, RequestProc r) {
    plugin = nr;
    progress = p;
    logger = l;
    request = r;
    main_thread = GetCurrentThreadId();
    return 0;
}

int __stdcall FsGetBackgroundFlags(void) { return BG_DOWNLOAD | BG_UPLOAD; }

void __stdcall FsGetDefRootName(char *name, int max) { lstrcpynA(name, "Patrik's WiFi Share", max); }

/* Verzie bez Unicode Total Commander vyžaduje, no keď sú tu tie s W, používa tie. */
int __stdcall FsInit(int nr, void *p, void *l, void *r) { (void)nr; (void)p; (void)l; (void)r; return 0; }
HANDLE __stdcall FsFindFirst(char *path, WIN32_FIND_DATAA *d) { (void)path; (void)d; SetLastError(ERROR_NO_MORE_FILES); return INVALID_HANDLE_VALUE; }
BOOL __stdcall FsFindNext(HANDLE h, WIN32_FIND_DATAA *d) { (void)h; (void)d; return FALSE; }

BOOL WINAPI DllMain(HINSTANCE dll, DWORD reason, void *reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        module = dll;
        InitializeCriticalSection(&guard);
        DisableThreadLibraryCalls(dll);
    }
    return TRUE;
}
