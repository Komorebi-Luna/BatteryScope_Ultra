/* SPDX-License-Identifier: GPL-3.0-only
 * BatteryScope Ultra in-place update helper (Win32, Unicode).
 * Runs outside the install folder, waits for the old process, backs up changed
 * program files (never data/), applies a full staged release or a delta overlay,
 * runs the new exe --self-test, launches it, rolls back on failure and cleans up.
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
    if (b && b[0]) swprintf(out, cap, L"%ls\\%ls", a, b);
    else swprintf(out, cap, L"%ls", a);
}

static void join_rel(wchar_t *out, size_t cap, const wchar_t *prefix, const wchar_t *name) {
    if (prefix && prefix[0]) swprintf(out, cap, L"%ls\\%ls", prefix, name);
    else swprintf(out, cap, L"%ls", name);
}

static int path_exists(const wchar_t *p) {
    return GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES;
}

static int is_dir(const wchar_t *p) {
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

static int is_file(const wchar_t *p) {
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static int ensure_dir(const wchar_t *p) {
    if (CreateDirectoryW(p, NULL)) return 1;
    DWORD e = GetLastError();
    if (e == ERROR_ALREADY_EXISTS && is_dir(p)) return 1;
    return 0;
}

static int ensure_dir_recursive(const wchar_t *path) {
    if (is_dir(path)) return 1;
    if (path_exists(path)) return 0;
    wchar_t tmp[MAXP];
    wcsncpy(tmp, path, MAXP - 1);
    tmp[MAXP - 1] = 0;
    wchar_t *slash = wcsrchr(tmp, L'\\');
    if (slash && slash > tmp + 2) {
        *slash = 0;
        if (!ensure_dir_recursive(tmp)) return 0;
    }
    return ensure_dir(path);
}

static int ensure_parent_dir(const wchar_t *filepath) {
    wchar_t tmp[MAXP];
    wcsncpy(tmp, filepath, MAXP - 1);
    tmp[MAXP - 1] = 0;
    wchar_t *slash = wcsrchr(tmp, L'\\');
    if (!slash) return 0;
    *slash = 0;
    return ensure_dir_recursive(tmp);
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

/* Copy all files under backup back over target (delta rollback). */
static int restore_files_tree(const wchar_t *src_dir, const wchar_t *rel, const wchar_t *target) {
    WList l = {0};
    if (!list_dir(src_dir, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        wchar_t s[MAXP], child_rel[MAXP], d[MAXP];
        join_path(s, MAXP, src_dir, l.names[i]);
        join_rel(child_rel, MAXP, rel, l.names[i]);
        join_path(d, MAXP, target, child_rel);
        if (is_dir(s)) {
            if (!ensure_dir_recursive(d) || !restore_files_tree(s, child_rel, target)) { ok = 0; break; }
        } else {
            if (!ensure_parent_dir(d) || !copy_file_retry(s, d)) {
                log_msg(L"delta restore failed: %ls -> %ls", s, d);
                ok = 0;
                break;
            }
        }
    }
    list_free(&l);
    return ok;
}

/* Overlay delta staging onto target, backing up overwritten old files into backup. */
static int overlay_tree(const wchar_t *src_dir, const wchar_t *rel, const wchar_t *target,
                        const wchar_t *backup, int *count) {
    WList l = {0};
    if (!list_dir(src_dir, &l)) { list_free(&l); return 0; }
    int ok = 1;
    for (int i = 0; i < l.n; i++) {
        wchar_t s[MAXP], child_rel[MAXP], t[MAXP], b[MAXP];
        join_path(s, MAXP, src_dir, l.names[i]);
        join_rel(child_rel, MAXP, rel, l.names[i]);
        if (is_dir(s)) {
            join_path(t, MAXP, target, child_rel);
            if (!ensure_dir_recursive(t) || !overlay_tree(s, child_rel, target, backup, count)) {
                ok = 0;
                break;
            }
            continue;
        }
        if (_wcsicmp(l.names[i], L"_delta_remove.txt") == 0) continue;
        join_path(t, MAXP, target, child_rel);
        join_path(b, MAXP, backup, child_rel);
        if (is_file(t)) {
            if (!ensure_parent_dir(b) || !copy_file_retry(t, b)) {
                log_msg(L"delta backup failed: %ls -> %ls", t, b);
                ok = 0;
                break;
            }
        } else if (is_dir(t)) {
            log_msg(L"delta target is unexpectedly a directory: %ls", t);
            ok = 0;
            break;
        }
        if (!ensure_parent_dir(t) || !copy_file_retry(s, t)) {
            log_msg(L"delta overlay failed: %ls -> %ls", s, t);
            ok = 0;
            break;
        }
        (*count)++;
    }
    list_free(&l);
    return ok;
}

static int valid_rel_path(const wchar_t *rel) {
    if (!rel || !rel[0]) return 0;
    if (rel[0] == L'\\' || rel[0] == L'/' || wcschr(rel, L':')) return 0;
    if (wcsstr(rel, L"..")) return 0;
    return 1;
}

/* Apply removals listed one per line (UTF-8) in staging\_delta_remove.txt. */
static int apply_removals(const wchar_t *staging, const wchar_t *target, const wchar_t *backup) {
    wchar_t path[MAXP];
    join_path(path, MAXP, staging, L"_delta_remove.txt");
    if (!is_file(path)) return 1;
    FILE *f = _wfopen(path, L"rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size <= 0 || size > 1024 * 1024) { fclose(f); return 1; }
    char *buf = (char *)malloc((size_t)size + 1);
    if (!buf) { fclose(f); return 0; }
    size_t got = fread(buf, 1, (size_t)size, f);
    fclose(f);
    buf[got] = 0;
    wchar_t *wide = (wchar_t *)malloc(((size_t)got + 1) * sizeof(wchar_t));
    if (!wide) { free(buf); return 0; }
    int wn = MultiByteToWideChar(CP_UTF8, 0, buf, (int)got, wide, (int)got + 1);
    free(buf);
    if (wn <= 0) { free(wide); return 0; }
    wide[wn] = 0;
    int ok = 1;
    wchar_t *line = wide;
    while (line && *line) {
        wchar_t *next = wcschr(line, L'\n');
        if (next) *next++ = 0;
        size_t len = wcslen(line);
        while (len && (line[len - 1] == L'\r' || line[len - 1] == L' ' || line[len - 1] == L'\t')) line[--len] = 0;
        if (len) {
            for (wchar_t *p = line; *p; p++) if (*p == L'/') *p = L'\\';
            if (!valid_rel_path(line)) {
                log_msg(L"delta remove path rejected: %ls", line);
                ok = 0;
                break;
            }
            wchar_t t[MAXP], b[MAXP];
            join_path(t, MAXP, target, line);
            if (is_file(t)) {
                join_path(b, MAXP, backup, line);
                if (!ensure_parent_dir(b) || !copy_file_retry(t, b)) {
                    log_msg(L"delta remove backup failed: %ls", t);
                    ok = 0;
                    break;
                }
                if (!remove_tree(t)) {
                    log_msg(L"delta remove delete failed: %ls", t);
                    ok = 0;
                    break;
                }
            } else if (is_dir(t)) {
                log_msg(L"delta remove target is directory: %ls", t);
                ok = 0;
                break;
            }
        }
        line = next;
    }
    free(wide);
    return ok;
}

/* Delete files introduced by the delta that did not exist before (no backup entry). */
static void delete_new_delta_files(const wchar_t *src_dir, const wchar_t *rel,
                                   const wchar_t *target, const wchar_t *backup) {
    WList l = {0};
    if (!list_dir(src_dir, &l)) { list_free(&l); return; }
    for (int i = 0; i < l.n; i++) {
        if (_wcsicmp(l.names[i], L"_delta_remove.txt") == 0) continue;
        wchar_t s[MAXP], child_rel[MAXP], t[MAXP], b[MAXP];
        join_path(s, MAXP, src_dir, l.names[i]);
        join_rel(child_rel, MAXP, rel, l.names[i]);
        if (is_dir(s)) {
            delete_new_delta_files(s, child_rel, target, backup);
            continue;
        }
        join_path(t, MAXP, target, child_rel);
        join_path(b, MAXP, backup, child_rel);
        if (is_file(t) && !is_file(b)) {
            SetFileAttributesW(t, FILE_ATTRIBUTE_NORMAL);
            DeleteFileW(t);
        }
    }
    list_free(&l);
}

static int rollback_delta(const wchar_t *staging, const wchar_t *target, const wchar_t *backup) {
    delete_new_delta_files(staging, L"", target, backup);
    int ok = restore_files_tree(backup, L"", target);
    remove_tree(backup);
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

static int run_self_test(const wchar_t *target, const wchar_t *exe_name) {
    wchar_t exe[MAXP], cmd[MAXP * 2];
    join_path(exe, MAXP, target, exe_name);
    swprintf(cmd, MAXP * 2, L"\"%ls\" --self-test", exe);
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, 0, NULL, target, &si, &pi)) {
        log_msg(L"self-test launch failed: %ls (err=%lu)", exe, GetLastError());
        return 0;
    }
    DWORD w = WaitForSingleObject(pi.hProcess, 90000);
    DWORD code = 1;
    if (w == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &code);
    else TerminateProcess(pi.hProcess, 1);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    log_msg(L"self-test result: wait=%lu exit=%lu", w, code);
    return w == WAIT_OBJECT_0 && code == 0;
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
    wchar_t mode[16] = L"full";
    if (!argv) return 10;
    for (int i = 1; i + 1 < argc; i += 2) {
        if (wcscmp(argv[i], L"--pid") == 0) wcsncpy(pid_s, argv[i + 1], 63);
        else if (wcscmp(argv[i], L"--mode") == 0) wcsncpy(mode, argv[i + 1], 15);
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
    int is_delta = _wcsicmp(mode, L"delta") == 0;
    g_log = _wfopen(log_path, L"a");
    log_msg(L"updater start mode=%ls pid=%ls from=%ls to=%ls", is_delta ? L"delta" : L"full", pid_s, old_ver, new_ver);

    DWORD pid = (DWORD)_wtoi(pid_s);
    HANDLE h = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (h) {
        WaitForSingleObject(h, 60000);
        CloseHandle(h);
    }
    Sleep(500);

    if (!path_exists(target) || !is_dir(target)) { log_msg(L"target missing: %ls", target); return 12; }
    if (!path_exists(staging) || !is_dir(staging)) { log_msg(L"staging missing: %ls", staging); return 13; }
    if (path_exists(backup)) { log_msg(L"backup already exists: %ls", backup); return 14; }
    if (!ensure_dir(backup)) { log_msg(L"cannot create backup: %ls (err=%lu)", backup, GetLastError()); return 15; }

    if (is_delta) {
        int count = 0;
        if (!overlay_tree(staging, L"", target, backup, &count) || !apply_removals(staging, target, backup)) {
            log_msg(L"delta overlay failed after %d files", count);
            rollback_delta(staging, target, backup);
            launch_process(target, exe, NULL, NULL, 0, NULL);
            return 16;
        }
        log_msg(L"delta overlay applied files=%d", count);
    } else {
        if (!move_all_except_data(target, backup)) {
            log_msg(L"backup move failed");
            restore_backup(backup, target);
            launch_process(target, exe, NULL, NULL, 0, NULL);
            return 17;
        }
        if (!copy_all_except_data(staging, target)) {
            log_msg(L"staging copy failed");
            remove_all_except_data(target);
            restore_backup(backup, target);
            launch_process(target, exe, NULL, NULL, 0, NULL);
            return 18;
        }
    }

    if (!run_self_test(target, exe)) {
        log_msg(L"new install self-test failed; rolling back");
        if (is_delta) rollback_delta(staging, target, backup);
        else { remove_all_except_data(target); restore_backup(backup, target); }
        launch_process(target, exe, NULL, NULL, 0, NULL);
        return 19;
    }
    PROCESS_INFORMATION pi;
    if (!launch_process(target, exe, old_ver, new_ver, 1, &pi)) {
        log_msg(L"new version launch failed; rolling back");
        if (is_delta) rollback_delta(staging, target, backup);
        else { remove_all_except_data(target); restore_backup(backup, target); }
        launch_process(target, exe, NULL, NULL, 0, NULL);
        return 20;
    }
    DWORD w = WaitForSingleObject(pi.hProcess, 5000);
    DWORD code = 0;
    if (w == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (w == WAIT_OBJECT_0 && code != 0) {
        log_msg(L"new version exited early with code %lu; rolling back", code);
        if (is_delta) rollback_delta(staging, target, backup);
        else { remove_all_except_data(target); restore_backup(backup, target); }
        launch_process(target, exe, NULL, NULL, 0, NULL);
        return 21;
    }
    log_msg(L"update success mode=%ls; new process alive=%d exit_code=%lu",
            is_delta ? L"delta" : L"full", w == WAIT_TIMEOUT ? 1 : 0, code);
    if (remove_tree(backup)) log_msg(L"backup cleaned");
    else log_msg(L"backup cleanup failed: %ls", backup);
    return 0;
}
