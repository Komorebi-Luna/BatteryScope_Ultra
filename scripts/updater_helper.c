/* SPDX-License-Identifier: GPL-3.0-only
 * BatteryScope Ultra in-place update helper (Win32, Unicode).
 * Runs outside the install folder: waits for the old process, backs up program
 * files (never data/), copies a verified staged release, launches the new exe,
 * rolls back on failure, and cleans the backup after a healthy launch.
 */
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <wchar.h>

#define MAXP 2048

typedef struct { wchar_t **names; int n; int cap; } WList;

static FILE *g_log = NULL;

static void log_msg(const wchar_t *fmt, ...) {
    if (!g_log) return;
    wchar_t buf[2048];
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf(buf, 2047, fmt, ap);
    va_end(ap);
    buf[2047] = 0;
    char utf8[4096];
    int n = WideCharToMultiByte(CP_UTF8, 0, buf, -1, utf8, (int)sizeof(utf8), NULL, NULL);
    if (n > 1) fwrite(utf8, 1, (size_t)(n - 1), g_log);
    fputc('\n', g_log);
    fflush(g_log);
}

static void list_free(WList *l) {
    if (!l) return;
    for (int i = 0; i < l->n; i++) free(l->names[i]);
    free(l->names);
    l->names = NULL;
    l->n = l->cap = 0;
}

static int list_add(WList *l, const wchar_t *name) {
    if (l->n >= l->cap) {
        int cap = l->cap ? l->cap * 2 : 16;
        wchar_t **p = (wchar_t **)realloc(l->names, (size_t)cap * sizeof(wchar_t *));
        if (!p) return 0;
        l->names = p;
        l->cap = cap;
    }
    wchar_t *copy = _wcsdup(name);
    if (!copy) return 0;
    l->names[l->n++] = copy;
    return 1;
}

static void join_path(wchar_t *out, size_t cap, const wchar_t *a, const wchar_t *b) {
    swprintf(out, cap, L"%ls\\%ls", a, b);
}

static int path_exists(const wchar_t *p) {
    return GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES;
}

static int is_dir(const wchar_t *p) {
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

static int ensure_dir(const wchar_t *p) {
    if (CreateDirectoryW(p, NULL)) return 1;
    DWORD e = GetLastError();
    if (e == ERROR_ALREADY_EXISTS && is_dir(p)) return 1;
    return 0;
}

static int list_dir(const wchar_t *dir, WList *l) {
    wchar_t pat[MAXP];
    swprintf(pat, MAXP, L"%ls\\*", dir);
    WIN32_FIND_DATAW fd;
    HANDLE h = FindFirstFileW(pat, &fd);
    if (h == INVALID_HANDLE_VALUE) {
        return GetLastError() == ERROR_FILE_NOT_FOUND ? 1 : 0;
    }
    int ok = 1;
    do {
        if (wcscmp(fd.cFileName, L".") == 0 || wcscmp(fd.cFileName, L"..") == 0) continue;
        if (!list_add(l, fd.cFileName)) { ok = 0; break; }
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return ok;
}

static int remove_tree(const wchar_t *path) {
    if (!path_exists(path)) return 1;
    DWORD attr = GetFileAttributesW(path);
    if (attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY)) {
        WList l = {0};
        if (!list_dir(path, &l)) { list_free(&l); return 0; }
        int ok = 1;
        for (int i = 0; i < l.n; i++) {
            wchar_t child[MAXP];
            join_path(child, MAXP, path, l.names[i]);
            if (!remove_tree(child)) ok = 0;
        }
        list_free(&l);
        if (!ok) return 0;
        SetFileAttributesW(path, FILE_ATTRIBUTE_NORMAL);
        if (RemoveDirectoryW(path)) return 1;
        Sleep(150);
        return RemoveDirectoryW(path) ? 1 : 0;
    }
    SetFileAttributesW(path, FILE_ATTRIBUTE_NORMAL);
    for (int i = 0; i < 20; i++) {
        if (DeleteFileW(path)) return 1;
        Sleep(100);
    }
    return 0;
}

static int copy_file_retry(const wchar_t *src, const wchar_t *dst) {
    for (int i = 0; i < 20; i++) {
        if (CopyFileW(src, dst, FALSE)) return 1;
        DWORD e = GetLastError();
        if (e == ERROR_FILE_NOT_FOUND || e == ERROR_PATH_NOT_FOUND) return 0;
        Sleep(100);
    }
    return 0;
}

static int copy_tree(const wchar_t *src, const wchar_t *dst) {
    if (is_dir(src)) {
        if (!ensure_dir(dst)) return 0;
        WList l = {0};
        if (!list_dir(src, &l)) { list_free(&l); return 0; }
        int ok = 1;
        for (int i = 0; i < l.n; i++) {
            wchar_t s[MAXP], d[MAXP];
            join_path(s, MAXP, src, l.names[i]);
            join_path(d, MAXP, dst, l.names[i]);
            if (!copy_tree(s, d)) { ok = 0; break; }
        }
        list_free(&l);
        return ok;
    }
    return copy_file_retry(src, dst);
}

static int move_entry(const wchar_t *src, const wchar_t *dst) {
    for (int i = 0; i < 30; i++) {
        if (MoveFileExW(src, dst, MOVEFILE_COPY_ALLOWED | MOVEFILE_WRITE_THROUGH)) return 1;
        DWORD e = GetLastError();
        if (e == ERROR_FILE_NOT_FOUND || e == ERROR_PATH_NOT_FOUND) return 0;
        Sleep(150);
    }
    return 0;
}

static int is_data_name(const wchar_t *name) {
    return _wcsicmp(name, L"data") == 0;
}

static int move_all_except_data(const wchar_t *src, const wchar_t *dst) {
    WList l = {0};
    if (!list_dir(src, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        if (is_data_name(l.names[i])) continue;
        wchar_t s[MAXP], d[MAXP];
        join_path(s, MAXP, src, l.names[i]);
        join_path(d, MAXP, dst, l.names[i]);
        if (!move_entry(s, d)) {
            log_msg(L"move failed: %ls -> %ls (err=%lu)", s, d, GetLastError());
            ok = 0;
            break;
        }
    }
    list_free(&l);
    return ok;
}

static int copy_all_except_data(const wchar_t *src, const wchar_t *dst) {
    WList l = {0};
    if (!list_dir(src, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        if (is_data_name(l.names[i])) continue;
        wchar_t s[MAXP], d[MAXP];
        join_path(s, MAXP, src, l.names[i]);
        join_path(d, MAXP, dst, l.names[i]);
        if (!copy_tree(s, d)) {
            log_msg(L"copy failed: %ls -> %ls (err=%lu)", s, d, GetLastError());
            ok = 0;
            break;
        }
    }
    list_free(&l);
    return ok;
}

static int remove_all_except_data(const wchar_t *target) {
    WList l = {0};
    if (!list_dir(target, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        if (is_data_name(l.names[i])) continue;
        wchar_t p[MAXP];
        join_path(p, MAXP, target, l.names[i]);
        if (!remove_tree(p)) {
            log_msg(L"remove failed: %ls (err=%lu)", p, GetLastError());
            ok = 0;
        }
    }
    list_free(&l);
    return ok;
}

static int restore_backup(const wchar_t *backup, const wchar_t *target) {
    WList l = {0};
    if (!list_dir(backup, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        wchar_t s[MAXP], d[MAXP];
        join_path(s, MAXP, backup, l.names[i]);
        join_path(d, MAXP, target, l.names[i]);
        if (!move_entry(s, d)) {
            log_msg(L"restore failed: %ls -> %ls (err=%lu)", s, d, GetLastError());
            ok = 0;
        }
    }
    list_free(&l);
    if (ok) RemoveDirectoryW(backup);
    return ok;
}

static int launch_process(const wchar_t *target, const wchar_t *exe_name,
                          const wchar_t *old_ver, const wchar_t *new_ver,
                          int updated, PROCESS_INFORMATION *out) {
    wchar_t exe[MAXP], cmd[MAXP * 2];
    join_path(exe, MAXP, target, exe_name);
    if (updated) {
        swprintf(cmd, MAXP * 2, L"\"%ls\" --updated-from \"%ls\" --updated-to \"%ls\"",
                 exe, old_ver ? old_ver : L"", new_ver ? new_ver : L"");
    } else {
        swprintf(cmd, MAXP * 2, L"\"%ls\"", exe);
    }
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, 0, NULL, target, &si, &pi)) {
        log_msg(L"launch failed: %ls (err=%lu)", exe, GetLastError());
        return 0;
    }
    if (out) {
        *out = pi;
    } else {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
    return 1;
}

static void remove_data_only_guard(void) {}
/* Keep data/ untouched during every rollback and replacement path. */

static int rollback_and_relaunch(const wchar_t *target, const wchar_t *backup,
                                const wchar_t *exe_name) {
    remove_all_except_data(target);
    if (!restore_backup(backup, target)) log_msg(L"rollback incomplete");
    else log_msg(L"rollback complete");
    launch_process(target, exe_name, NULL, NULL, 0, NULL);
    return 0;
}

static void trim_slashes(wchar_t *s) {
    size_t n = wcslen(s);
    while (n > 3 && (s[n - 1] == L'\\' || s[n - 1] == L'/')) s[--n] = 0;
}

int WINAPI WinMain(HINSTANCE hInst, HINSTANCE hPrev, LPSTR lpCmdLine, int nCmdShow) {
    (void)hInst; (void)hPrev; (void)lpCmdLine; (void)nCmdShow;
    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    wchar_t pid_s[64] = L"", staging[MAXP] = L"", target[MAXP] = L"", exe[MAXP] = L"";
    wchar_t backup[MAXP] = L"", log_path[MAXP] = L"", old_ver[64] = L"", new_ver[64] = L"";
    if (!argv) return 10;
    for (int i = 1; i + 1 < argc; i += 2) {
        if (wcscmp(argv[i], L"--pid") == 0) wcsncpy(pid_s, argv[i + 1], 63);
        else if (wcscmp(argv[i], L"--staging") == 0) wcsncpy(staging, argv[i + 1], MAXP - 1);
        else if (wcscmp(argv[i], L"--target") == 0) wcsncpy(target, argv[i + 1], MAXP - 1);
        else if (wcscmp(argv[i], L"--exe") == 0) wcsncpy(exe, argv[i + 1], MAXP - 1);
        else if (wcscmp(argv[i], L"--backup") == 0) wcsncpy(backup, argv[i + 1], MAXP - 1);
        else if (wcscmp(argv[i], L"--log") == 0) wcsncpy(log_path, argv[i + 1], MAXP - 1);
        else if (wcscmp(argv[i], L"--old-version") == 0) wcsncpy(old_ver, argv[i + 1], 63);
        else if (wcscmp(argv[i], L"--new-version") == 0) wcsncpy(new_ver, argv[i + 1], 63);
    }
    LocalFree(argv);
    trim_slashes(staging); trim_slashes(target); trim_slashes(backup); trim_slashes(log_path);
    if (!pid_s[0] || !staging[0] || !target[0] || !exe[0] || !backup[0] || !log_path[0]) return 11;
    g_log = _wfopen(log_path, L"a");
    log_msg(L"updater start pid=%ls from=%ls to=%ls", pid_s, old_ver, new_ver);

    DWORD pid = (DWORD)_wtoi(pid_s);
    HANDLE h = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (h) {
        WaitForSingleObject(h, 60000);
        CloseHandle(h);
    }
    Sleep(500);

    if (!path_exists(target) || !is_dir(target)) {
        log_msg(L"target missing: %ls", target);
        return 12;
    }
    if (!path_exists(staging) || !is_dir(staging)) {
        log_msg(L"staging missing: %ls", staging);
        return 13;
    }
    if (path_exists(backup)) {
        log_msg(L"backup already exists: %ls", backup);
        return 14;
    }
    if (!ensure_dir(backup)) {
        log_msg(L"cannot create backup: %ls (err=%lu)", backup, GetLastError());
        return 15;
    }
    if (!move_all_except_data(target, backup)) {
        log_msg(L"backup move failed");
        restore_backup(backup, target);
        launch_process(target, exe, NULL, NULL, 0, NULL);
        return 16;
    }
    if (!copy_all_except_data(staging, target)) {
        log_msg(L"staging copy failed");
        rollback_and_relaunch(target, backup, exe);
        return 17;
    }
    PROCESS_INFORMATION pi;
    if (!launch_process(target, exe, old_ver, new_ver, 1, &pi)) {
        log_msg(L"new version launch failed");
        rollback_and_relaunch(target, backup, exe);
        return 18;
    }
    DWORD w = WaitForSingleObject(pi.hProcess, 5000);
    DWORD code = 0;
    if (w == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (w == WAIT_OBJECT_0 && code != 0) {
        log_msg(L"new version exited early with code %lu; rolling back", code);
        rollback_and_relaunch(target, backup, exe);
        return 19;
    }
    log_msg(L"update success; new process alive=%d exit_code=%lu", w == WAIT_TIMEOUT ? 1 : 0, code);
    if (remove_tree(backup)) log_msg(L"backup cleaned");
    else log_msg(L"backup cleanup failed: %ls", backup);
    return 0;
}
