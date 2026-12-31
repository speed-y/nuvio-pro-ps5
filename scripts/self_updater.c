/* Out-of-sandbox PS5 self-update payload for Nuvio Pro (PPSA99996).
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Staging, verification, permission normalization, ShadowMountPlus refresh,
 * ProsperoStore receipt sync and atomic swap flow adapted from
 * ps5-native-app-boilerplate / animatian112/ytps5-sponsorblock (GPL-3.0-or-later).
 * Uses zlib (ps5-payload-sdk) and vendor/sha256.c with no vendored zip library.
 */
#ifdef __linux__
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#endif

#include <stddef.h>
#include "ps5_self_update_protocol.h"
#include "webui_roots.h"
#include "../vendor/sha256.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#include <zlib.h>

#ifndef SELF_UPDATE_LIBRARY
#include <ps5/klog.h>
#include <sys/mount.h>
int sceKernelSendNotificationRequest(int device, void *request, size_t size, int blocking);
#endif

#if !defined(SELF_UPDATE_LIBRARY) || defined(SELF_UPDATE_CHANNEL_PROBE)
/* One stdin byte consumed while checking whether the loader connection is open. */
static int s_stdin_held = -1;

#ifndef SELF_UPDATE_CHANNEL_PROBE
static long stdin_read_cb(void *user, void *data, size_t size)
{
    if (size > 0 && s_stdin_held >= 0) {
        ((uint8_t *)data)[0] = (uint8_t)s_stdin_held;
        s_stdin_held = -1;
        return 1;
    }
    int fd = (int)(intptr_t)user;
    for (;;) {
        ssize_t n = read(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        return (long)n;
    }
}
#endif

/* Announce on stdout, then return 1 when stdin is still open.
 * A section-bounded loader keeps this connection. An EOF-reading loader
 * has already closed stdin, so the helper connects back instead. */
static int helper_loader_channel_ready(void)
{
    const char banner[] = SELF_UPDATE_LOADER_BANNER "\n";
    size_t banner_len = sizeof banner - 1;
    size_t sent = 0;
    while (sent < banner_len) {
        ssize_t n = write(STDOUT_FILENO, banner + sent, banner_len - sent);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        sent += (size_t)n;
    }

    struct pollfd pfd = {STDIN_FILENO, POLLIN, 0};
    int rc;
    do {
        rc = poll(&pfd, 1, 0);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) return 0;
    if (rc == 0) return 1;

    int flags = fcntl(STDIN_FILENO, F_GETFL, 0);
    if (flags < 0) return 0;
    if (fcntl(STDIN_FILENO, F_SETFL, flags | O_NONBLOCK) != 0) return 0;
    unsigned char c = 0;
    ssize_t n;
    do {
        n = read(STDIN_FILENO, &c, 1);
    } while (n < 0 && errno == EINTR);
    int saved = errno;
    (void)fcntl(STDIN_FILENO, F_SETFL, flags);
    if (n == 1) {
        s_stdin_held = (int)c;
        return 1;
    }
    if (n < 0 && (saved == EAGAIN || saved == EWOULDBLOCK)) return 1;
    return 0;
}
#endif

typedef struct {
    long (*read)(void *user, void *data, size_t size);
    long (*write)(void *user, const void *data, size_t size);
    void *user;
} self_update_io_t;

typedef struct {
    const char *const *roots;
    const char *const *drives;
    const char *registered;
    const char *sandboxes;
    const char *store_receipts;
    unsigned exit_wait_ms;
    unsigned settle_ms;
    int (*space)(void *user, const char *path, uint64_t *bytes);
    void (*notify)(void *user, const char *message);
    void (*log)(void *user, const char *line);
    void (*sleep_ms)(void *user, unsigned ms);
    void *user;
} self_update_env_t;

enum {
    K_PATH = 1024,
    K_CHILDREN = 4096,
    K_PARAM_MAX = 65536,
    K_EOCD_SCAN = 66000
};

static const uint64_t K_DOWNLOAD_MARGIN = 16ull << 20;
static const uint64_t K_UNPACK_MARGIN = 64ull << 20;

static const char *const K_DEFAULT_DRIVES[] = {
    "/data", "/mnt/ext0", "/mnt/ext1",
    "/mnt/usb0", "/mnt/usb1", "/mnt/usb2", "/mnt/usb3",
    "/mnt/usb4", "/mnt/usb5", "/mnt/usb6", "/mnt/usb7",
    NULL
};

typedef enum { KIND_ABSENT = 0, KIND_FILE, KIND_DIR, KIND_OTHER, KIND_UNKNOWN } path_kind_t;

static path_kind_t path_kind(const char *path)
{
    struct stat st;
    if (lstat(path, &st) != 0)
        return (errno == ENOENT || errno == ENOTDIR) ? KIND_ABSENT : KIND_UNKNOWN;
    if (S_ISDIR(st.st_mode)) return KIND_DIR;
    if (S_ISREG(st.st_mode)) return KIND_FILE;
    return KIND_OTHER;
}

static bool join_path(char *out, size_t cap, const char *a, const char *b)
{
    int n = snprintf(out, cap, "%s/%s", a, b);
    return n > 0 && (size_t)n < cap;
}

static bool make_dir_one(const char *path)
{
    return mkdir(path, 0755) == 0 || (errno == EEXIST && path_kind(path) == KIND_DIR);
}

static bool make_dir_parents(const char *base, const char *rel)
{
    char cur[K_PATH];
    if (strlen(base) >= sizeof cur) return false;
    strcpy(cur, base);
    const char *p = rel;
    while (*p) {
        const char *slash = strchr(p, '/');
        if (!slash) break;
        size_t seg = (size_t)(slash - p);
        size_t len = strlen(cur);
        if (seg == 0 || len + 1 + seg >= sizeof cur) return false;
        cur[len] = '/';
        memcpy(cur + len + 1, p, seg);
        cur[len + 1 + seg] = '\0';
        if (!make_dir_one(cur)) return false;
        p = slash + 1;
    }
    return true;
}

static bool sync_dir(const char *path)
{
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (fd < 0) return false;
    bool ok = fsync(fd) == 0;
    return close(fd) == 0 && ok;
}

static bool read_small(const char *path, size_t limit, char **out_buf, size_t *out_len)
{
    *out_buf = NULL;
    *out_len = 0;
    int fd = open(path, O_RDONLY | O_NOFOLLOW);
    if (fd < 0) return false;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 0 ||
        (uint64_t)st.st_size > limit) {
        close(fd);
        return false;
    }
    size_t cap = (size_t)st.st_size;
    char *buf = (char *)malloc(cap + 1);
    if (!buf) {
        close(fd);
        return false;
    }
    size_t got = 0;
    bool ok = true;
    while (got < cap) {
        ssize_t n = read(fd, buf + got, cap - got);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            ok = (n == 0);
            break;
        }
        got += (size_t)n;
    }
    close(fd);
    if (!ok) {
        free(buf);
        return false;
    }
    buf[got] = '\0';
    *out_buf = buf;
    *out_len = got;
    return true;
}

static bool copy_file_atomic(const char *from, const char *to)
{
    int src = open(from, O_RDONLY | O_NOFOLLOW);
    struct stat st;
    if (src < 0 || fstat(src, &st) != 0 || !S_ISREG(st.st_mode)) {
        if (src >= 0) close(src);
        return false;
    }
    char tmp[K_PATH];
    int tn = snprintf(tmp, sizeof tmp, "%s.upd-tmp", to);
    if (tn <= 0 || (size_t)tn >= sizeof tmp) {
        close(src);
        return false;
    }
    unlink(tmp);
    int dst = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0644);
    if (dst < 0) {
        close(src);
        return false;
    }
    char *buf = (char *)malloc(SELF_UPDATE_CHUNK);
    bool ok = (buf != NULL);
    while (ok) {
        ssize_t n = read(src, buf, SELF_UPDATE_CHUNK);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            ok = (n == 0);
            break;
        }
        for (ssize_t done = 0; ok && done < n;) {
            ssize_t w = write(dst, buf + done, (size_t)(n - done));
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) ok = false;
            else done += w;
        }
    }
    free(buf);
    close(src);
    ok = fsync(dst) == 0 && ok;
    ok = close(dst) == 0 && ok;
    ok = ok && rename(tmp, to) == 0;
    if (!ok) unlink(tmp);
    return ok;
}

static bool remove_tree_depth(const char *path, unsigned depth)
{
    struct stat st;
    if (lstat(path, &st) != 0)
        return errno == ENOENT;
    if (!S_ISDIR(st.st_mode))
        return unlink(path) == 0 || errno == ENOENT;
    if (depth > 64) return false;
    DIR *dir = opendir(path);
    if (!dir) return errno == ENOENT;
    bool ok = true;
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
        char child[K_PATH];
        if (!join_path(child, sizeof child, path, de->d_name) ||
            !remove_tree_depth(child, depth + 1)) {
            ok = false;
        }
    }
    closedir(dir);
    if (!ok) return false;
    return rmdir(path) == 0 || errno == ENOENT;
}

static bool remove_tree(const char *path)
{
    return remove_tree_depth(path, 0);
}

static bool open_permissions_depth(const char *path, unsigned depth)
{
    path_kind_t k = path_kind(path);
    if ((k != KIND_DIR && k != KIND_FILE) || depth > 32) return false;
    if (chmod(path, 0777) != 0) return false;
    if (chown(path, 0, 0) != 0) {} /* best effort; mode 0777 is what prevents EACCES */
    if (k == KIND_FILE) return true;
    DIR *dir = opendir(path);
    if (!dir) return false;
    bool ok = true;
    struct dirent *de;
    while (ok && (de = readdir(dir)) != NULL) {
        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
        char child[K_PATH];
        if (!join_path(child, sizeof child, path, de->d_name) ||
            !open_permissions_depth(child, depth + 1))
            ok = false;
    }
    closedir(dir);
    return ok;
}

static bool valid_title_id(const char *s)
{
    if (!s || strlen(s) != 9) return false;
    for (size_t i = 0; i < 9; ++i) {
        if (i < 4) {
            if (s[i] < 'A' || s[i] > 'Z') return false;
        } else {
            if (s[i] < '0' || s[i] > '9') return false;
        }
    }
    return true;
}

static bool parse_content_version(const char *s, unsigned parts[3])
{
    if (!s) return false;
    unsigned a = 0, b = 0, c = 0;
    int n = 0;
    if (sscanf(s, "%u.%u.%u%n", &a, &b, &c, &n) != 3 || n <= 0 || s[n] != '\0')
        return false;
    if (a > 999 || b > 999 || c > 999) return false;
    parts[0] = a;
    parts[1] = b;
    parts[2] = c;
    return true;
}

static int compare_content_version(const char *a, const char *b, bool *ok)
{
    unsigned pa[3], pb[3];
    if (!parse_content_version(a, pa) || !parse_content_version(b, pb)) {
        if (ok) *ok = false;
        return 0;
    }
    if (ok) *ok = true;
    for (int i = 0; i < 3; ++i) {
        if (pa[i] != pb[i]) return pa[i] > pb[i] ? 1 : -1;
    }
    return 0;
}

static bool valid_hex64(const char *s)
{
    if (!s || strlen(s) != 64) return false;
    for (size_t i = 0; i < 64; ++i) {
        if (!isxdigit((unsigned char)s[i])) return false;
    }
    return true;
}

static bool digest_matches_hex(const uint8_t digest[32], const char *hex)
{
    static const char d[] = "0123456789abcdef";
    char got[65];
    for (int i = 0; i < 32; ++i) {
        got[i * 2] = d[digest[i] >> 4];
        got[i * 2 + 1] = d[digest[i] & 15];
    }
    got[64] = '\0';
    for (int i = 0; i < 64; ++i) {
        if (tolower((unsigned char)hex[i]) != got[i]) return false;
    }
    return true;
}

static void sanitize_shown(const char *in, size_t limit, const char *fallback, char *out, size_t cap)
{
    size_t n = 0;
    if (in) {
        for (size_t i = 0; in[i] && n < limit && n + 1 < cap; ++i) {
            unsigned char c = (unsigned char)in[i];
            if (c < 0x20 || c == 0x7f) continue;
            out[n++] = (char)c;
        }
    }
    out[n] = '\0';
    if (n == 0) snprintf(out, cap, "%s", fallback);
}

/* Minimal flat JSON string lookup (handles unescaped flat fields in param.json and receipts). */
static bool json_string_span(const char *body, const char *key, size_t *at, size_t *len)
{
    char needle[96];
    int nn = snprintf(needle, sizeof needle, "\"%s\"", key);
    if (nn <= 0 || (size_t)nn >= sizeof needle) return false;
    const char *p = body;
    while ((p = strstr(p, needle)) != NULL) {
        const char *q = p + (size_t)nn;
        while (*q == ' ' || *q == '\t' || *q == '\r' || *q == '\n') ++q;
        if (*q != ':') {
            p += (size_t)nn;
            continue;
        }
        ++q;
        while (*q == ' ' || *q == '\t' || *q == '\r' || *q == '\n') ++q;
        if (*q != '"') return false;
        const char *start = q + 1;
        const char *end = strchr(start, '"');
        if (!end) return false;
        for (const char *c = start; c < end; ++c) {
            if (*c == '\\') return false;
        }
        *at = (size_t)(start - body);
        *len = (size_t)(end - start);
        return true;
    }
    return false;
}

static bool json_read_string(const char *body, const char *key, char *out, size_t cap)
{
    size_t at = 0, len = 0;
    if (!json_string_span(body, key, &at, &len) || len + 1 > cap) return false;
    memcpy(out, body + at, len);
    out[len] = '\0';
    return true;
}

static bool read_param_json(const char *folder, char title[16], char version[24])
{
    char path[K_PATH];
    if (!join_path(path, sizeof path, folder, "sce_sys/param.json")) return false;
    char *body = NULL;
    size_t len = 0;
    if (!read_small(path, K_PARAM_MAX, &body, &len)) return false;
    bool ok = json_read_string(body, "titleId", title, 16) &&
              json_read_string(body, "contentVersion", version, 24);
    free(body);
    return ok;
}

/* ---- ZIP central-directory inspector and streaming zlib extractor ---- */

static uint16_t rd16(const uint8_t *p)
{
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

typedef struct {
    char *relative;
    uint32_t local_offset;
    uint32_t comp_size;
    uint32_t uncomp_size;
    uint32_t crc;
    uint16_t method;
    bool is_dir;
} zip_entry_t;

typedef struct {
    zip_entry_t *entries;
    size_t count;
    uint64_t total_unpacked;
} zip_manifest_t;

static void zip_manifest_free(zip_manifest_t *m)
{
    if (!m) return;
    for (size_t i = 0; i < m->count; ++i) free(m->entries[i].relative);
    free(m->entries);
    m->entries = NULL;
    m->count = 0;
    m->total_unpacked = 0;
}

static bool valid_zip_relpath(const char *raw, size_t raw_len, const char *title,
                              char *out, size_t cap, bool *is_dir_out)
{
    if (raw_len == 0 || raw_len >= cap) return false;
    for (size_t i = 0; i < raw_len; ++i) {
        unsigned char c = (unsigned char)raw[i];
        if (c < 0x20 || c == 0x7f || c == '\\') return false;
    }
    if (raw[0] == '/') return false;
    size_t tlen = strlen(title);
    if (raw_len < tlen + 1 || memcmp(raw, title, tlen) != 0 || raw[tlen] != '/')
        return false;
    const char *sub = raw + tlen + 1;
    size_t slen = raw_len - (tlen + 1);
    if (slen == 0) {
        out[0] = '\0';
        *is_dir_out = true;
        return true;
    }
    bool trailing_slash = (sub[slen - 1] == '/');
    if (trailing_slash) --slen;
    if (slen == 0 || slen >= cap) return false;
    /* Validate path components: no empty segments, ".", or "..". */
    size_t i = 0;
    while (i < slen) {
        size_t start = i;
        while (i < slen && sub[i] != '/') ++i;
        size_t seg = i - start;
        if (seg == 0 || (seg == 1 && sub[start] == '.') ||
            (seg == 2 && sub[start] == '.' && sub[start + 1] == '.'))
            return false;
        if (i < slen && sub[i] == '/') ++i;
    }
    memcpy(out, sub, slen);
    out[slen] = '\0';
    *is_dir_out = trailing_slash;
    return true;
}

static bool pread_exact(int fd, void *buf, size_t len, off_t off)
{
    uint8_t *p = (uint8_t *)buf;
    size_t done = 0;
    while (done < len) {
        ssize_t n = pread(fd, p + done, len - done, off + (off_t)done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        done += (size_t)n;
    }
    return true;
}

static bool inspect_zip(const char *archive, const char *title, zip_manifest_t *out,
                        char *err, size_t err_cap)
{
    memset(out, 0, sizeof *out);
    int fd = open(archive, O_RDONLY | O_NOFOLLOW);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 22) {
        if (fd >= 0) close(fd);
        snprintf(err, err_cap, "The download is not a valid archive");
        return false;
    }
    uint64_t fsize = (uint64_t)st.st_size;
    size_t scan_len = fsize < K_EOCD_SCAN ? (size_t)fsize : K_EOCD_SCAN;
    uint8_t *tail = (uint8_t *)malloc(scan_len);
    if (!tail || !pread_exact(fd, tail, scan_len, (off_t)(fsize - scan_len))) {
        free(tail);
        close(fd);
        snprintf(err, err_cap, "The download archive could not be read");
        return false;
    }
    ssize_t eocd_pos = -1;
    for (ssize_t i = (ssize_t)scan_len - 22; i >= 0; --i) {
        if (rd32(tail + i) == 0x06054b50u) {
            uint16_t comment_len = rd16(tail + i + 20);
            if ((size_t)i + 22 + comment_len == scan_len) {
                eocd_pos = i;
                break;
            }
        }
    }
    if (eocd_pos < 0) {
        free(tail);
        close(fd);
        snprintf(err, err_cap, "The download archive has no central directory");
        return false;
    }
    uint16_t disk = rd16(tail + eocd_pos + 4);
    uint16_t cd_disk = rd16(tail + eocd_pos + 6);
    uint16_t total_entries = rd16(tail + eocd_pos + 10);
    uint32_t cd_size = rd32(tail + eocd_pos + 12);
    uint32_t cd_offset = rd32(tail + eocd_pos + 16);
    free(tail);

    if (disk != 0 || cd_disk != 0 || total_entries == 0 ||
        total_entries > SELF_UPDATE_MAX_ENTRIES ||
        cd_size == 0 || cd_size > (16u << 20) ||
        (uint64_t)cd_offset + (uint64_t)cd_size > fsize) {
        close(fd);
        snprintf(err, err_cap, "The download archive directory is invalid");
        return false;
    }

    uint8_t *cd = (uint8_t *)malloc(cd_size);
    if (!cd || !pread_exact(fd, cd, cd_size, (off_t)cd_offset)) {
        free(cd);
        close(fd);
        snprintf(err, err_cap, "The download archive directory could not be read");
        return false;
    }
    close(fd);

    out->entries = (zip_entry_t *)calloc(total_entries, sizeof(zip_entry_t));
    if (!out->entries) {
        free(cd);
        snprintf(err, err_cap, "Out of memory reading archive");
        return false;
    }

    size_t pos = 0;
    for (uint16_t idx = 0; idx < total_entries; ++idx) {
        if (pos + 46 > cd_size || rd32(cd + pos) != 0x02014b50u) {
            snprintf(err, err_cap, "Archive entry header is corrupt");
            goto fail;
        }
        uint16_t flags = rd16(cd + pos + 8);
        uint16_t method = rd16(cd + pos + 10);
        uint32_t crc = rd32(cd + pos + 16);
        uint32_t comp_size = rd32(cd + pos + 20);
        uint32_t uncomp_size = rd32(cd + pos + 24);
        uint16_t name_len = rd16(cd + pos + 28);
        uint16_t extra_len = rd16(cd + pos + 30);
        uint16_t cmt_len = rd16(cd + pos + 32);
        uint16_t ver_made = rd16(cd + pos + 4);
        uint32_t ext_attr = rd32(cd + pos + 38);
        uint32_t local_off = rd32(cd + pos + 42);
        if (pos + 46 + name_len + extra_len + cmt_len > cd_size) {
            snprintf(err, err_cap, "Archive entry overflows directory");
            goto fail;
        }
        if ((flags & 0x0001u) != 0) {
            snprintf(err, err_cap, "Encrypted archive entries are not allowed");
            goto fail;
        }
        /* Reject Unix symlinks / special files. */
        if ((ver_made >> 8) == 3) {
            uint32_t mode = (ext_attr >> 16) & 0170000u;
            if (mode != 0 && mode != 0100000u && mode != 0040000u) {
                snprintf(err, err_cap, "Archive contains a symlink or special file");
                goto fail;
            }
        }
        if (method != 0 && method != 8) {
            snprintf(err, err_cap, "Archive uses an unsupported compression method");
            goto fail;
        }
        char rel[K_PATH];
        bool is_dir = false;
        if (!valid_zip_relpath((const char *)(cd + pos + 46), name_len, title,
                               rel, sizeof rel, &is_dir)) {
            snprintf(err, err_cap, "Archive contains an unexpected path");
            goto fail;
        }
        pos += 46u + name_len + extra_len + cmt_len;
        if (is_dir && rel[0] == '\0') continue; /* top-level <TITLE>/ entry */
        for (size_t j = 0; j < out->count; ++j) {
            if (strcmp(out->entries[j].relative, rel) == 0) {
                snprintf(err, err_cap, "Archive contains a duplicate path");
                goto fail;
            }
        }
        if ((uint64_t)local_off + 30u > fsize ||
            (uint64_t)comp_size > fsize ||
            (uint64_t)uncomp_size > SELF_UPDATE_MAX_UNPACKED - out->total_unpacked) {
            snprintf(err, err_cap, "Archive unpacked size exceeds limit");
            goto fail;
        }
        zip_entry_t *e = &out->entries[out->count++];
        e->relative = strdup(rel);
        if (!e->relative) {
            snprintf(err, err_cap, "Out of memory reading archive");
            goto fail;
        }
        e->local_offset = local_off;
        e->comp_size = comp_size;
        e->uncomp_size = uncomp_size;
        e->crc = crc;
        e->method = method;
        e->is_dir = is_dir;
        if (!is_dir) out->total_unpacked += uncomp_size;
    }
    free(cd);
    if (out->count == 0) {
        snprintf(err, err_cap, "Archive has no title files");
        zip_manifest_free(out);
        return false;
    }
    return true;

fail:
    free(cd);
    zip_manifest_free(out);
    return false;
}

static bool extract_zip(const char *archive, const zip_manifest_t *manifest,
                        const char *staged, atomic_bool *cancelled,
                        atomic_uint_least64_t *written, char *err, size_t err_cap)
{
    if (!make_dir_one(staged)) {
        snprintf(err, err_cap, "Could not create staging folder");
        return false;
    }
    int zfd = open(archive, O_RDONLY | O_NOFOLLOW);
    if (zfd < 0) {
        snprintf(err, err_cap, "Could not open downloaded archive");
        return false;
    }
    uint8_t *in_buf = (uint8_t *)malloc(SELF_UPDATE_CHUNK);
    uint8_t *out_buf = (uint8_t *)malloc(SELF_UPDATE_CHUNK);
    if (!in_buf || !out_buf) {
        free(in_buf);
        free(out_buf);
        close(zfd);
        snprintf(err, err_cap, "Out of memory unpacking archive");
        return false;
    }

    bool ok = true;
    for (size_t i = 0; ok && i < manifest->count; ++i) {
        if (atomic_load(cancelled)) {
            snprintf(err, err_cap, "Cancelled");
            ok = false;
            break;
        }
        const zip_entry_t *e = &manifest->entries[i];
        char dst_path[K_PATH];
        if (!join_path(dst_path, sizeof dst_path, staged, e->relative)) {
            snprintf(err, err_cap, "Path too long while unpacking");
            ok = false;
            break;
        }
        if (e->is_dir) {
            if (!make_dir_parents(staged, e->relative) || !make_dir_one(dst_path)) {
                snprintf(err, err_cap, "Could not create folder while unpacking");
                ok = false;
            }
            continue;
        }
        if (!make_dir_parents(staged, e->relative)) {
            snprintf(err, err_cap, "Could not create parent folder while unpacking");
            ok = false;
            break;
        }
        uint8_t lhdr[30];
        if (!pread_exact(zfd, lhdr, 30, (off_t)e->local_offset) ||
            rd32(lhdr) != 0x04034b50u) {
            snprintf(err, err_cap, "Corrupt local header in archive");
            ok = false;
            break;
        }
        off_t data_off = (off_t)e->local_offset + 30 + rd16(lhdr + 26) + rd16(lhdr + 28);
        int ofd = open(dst_path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0644);
        if (ofd < 0) {
            snprintf(err, err_cap, "Could not create staged file");
            ok = false;
            break;
        }

        uLong crc = crc32(0L, Z_NULL, 0);
        uint64_t total_out = 0;

        if (e->method == 0) {
            if (e->comp_size != e->uncomp_size) {
                snprintf(err, err_cap, "Invalid stored entry size");
                ok = false;
            }
            uint32_t rem = e->comp_size;
            off_t cur = data_off;
            while (ok && rem > 0) {
                if (atomic_load(cancelled)) {
                    snprintf(err, err_cap, "Cancelled");
                    ok = false;
                    break;
                }
                size_t want = rem < SELF_UPDATE_CHUNK ? rem : SELF_UPDATE_CHUNK;
                if (!pread_exact(zfd, in_buf, want, cur)) {
                    snprintf(err, err_cap, "Truncated archive data");
                    ok = false;
                    break;
                }
                cur += (off_t)want;
                rem -= (uint32_t)want;
                crc = crc32(crc, in_buf, (uInt)want);
                for (size_t done = 0; ok && done < want;) {
                    ssize_t w = write(ofd, in_buf + done, want - done);
                    if (w < 0 && errno == EINTR) continue;
                    if (w <= 0) {
                        snprintf(err, err_cap, "Failed writing staged file");
                        ok = false;
                    } else {
                        done += (size_t)w;
                    }
                }
                total_out += want;
                atomic_fetch_add(written, want);
            }
        } else {
            z_stream zs;
            memset(&zs, 0, sizeof zs);
            if (inflateInit2(&zs, -MAX_WBITS) != Z_OK) {
                snprintf(err, err_cap, "Could not initialize decompressor");
                ok = false;
            } else {
                uint32_t rem = e->comp_size;
                off_t cur = data_off;
                bool z_end = false;
                while (ok && !z_end) {
                    if (atomic_load(cancelled)) {
                        snprintf(err, err_cap, "Cancelled");
                        ok = false;
                        break;
                    }
                    if (zs.avail_in == 0 && rem > 0) {
                        size_t want = rem < SELF_UPDATE_CHUNK ? rem : SELF_UPDATE_CHUNK;
                        if (!pread_exact(zfd, in_buf, want, cur)) {
                            snprintf(err, err_cap, "Truncated compressed archive data");
                            ok = false;
                            break;
                        }
                        cur += (off_t)want;
                        rem -= (uint32_t)want;
                        zs.next_in = in_buf;
                        zs.avail_in = (uInt)want;
                    }
                    zs.next_out = out_buf;
                    zs.avail_out = (uInt)SELF_UPDATE_CHUNK;
                    int zrc = inflate(&zs, Z_NO_FLUSH);
                    size_t produced = SELF_UPDATE_CHUNK - zs.avail_out;
                    if (produced > 0) {
                        if (total_out + produced > e->uncomp_size) {
                            snprintf(err, err_cap, "Decompressed entry exceeded declared size");
                            ok = false;
                            break;
                        }
                        crc = crc32(crc, out_buf, (uInt)produced);
                        for (size_t done = 0; ok && done < produced;) {
                            ssize_t w = write(ofd, out_buf + done, produced - done);
                            if (w < 0 && errno == EINTR) continue;
                            if (w <= 0) {
                                snprintf(err, err_cap, "Failed writing unpacked file");
                                ok = false;
                            } else {
                                done += (size_t)w;
                            }
                        }
                        total_out += produced;
                        atomic_fetch_add(written, produced);
                    }
                    if (zrc == Z_STREAM_END) {
                        z_end = true;
                    } else if (zrc != Z_OK) {
                        snprintf(err, err_cap, "Decompression failed on archive");
                        ok = false;
                    } else if (zs.avail_in == 0 && rem == 0 && produced == 0) {
                        snprintf(err, err_cap, "Incomplete compressed stream");
                        ok = false;
                    }
                }
                inflateEnd(&zs);
            }
        }

        if (ok && (total_out != e->uncomp_size || (uint32_t)crc != e->crc)) {
            snprintf(err, err_cap, "Archive file checksum mismatch");
            ok = false;
        }
        if (ok && fsync(ofd) != 0) {
            snprintf(err, err_cap, "Could not flush staged file");
            ok = false;
        }
        if (close(ofd) != 0 && ok) {
            snprintf(err, err_cap, "Could not close staged file");
            ok = false;
        }
    }

    free(in_buf);
    free(out_buf);
    close(zfd);
    return ok;
}

/* ---- Installed copy discovery, atomic swap, ShadowMountPlus & ProsperoStore ---- */

static int mounted_source(const self_update_env_t *env, const char *title,
                          char *out, size_t cap)
{
    if (!env->registered || !env->registered[0]) return 0;
    char app[K_PATH], lnk[K_PATH], img[K_PATH];
    if (snprintf(app, sizeof app, "%s/app/%s", env->registered, title) >= (int)sizeof app)
        return 0;
    if (!join_path(lnk, sizeof lnk, app, "mount.lnk") ||
        !join_path(img, sizeof img, app, "mount_img.lnk"))
        return 0;
    char *body = NULL;
    size_t len = 0;
    if (!read_small(lnk, 1024, &body, &len))
        return path_kind(img) == KIND_FILE ? -1 : 0;
    while (len > 0 && (body[len - 1] == '\n' || body[len - 1] == '\r' ||
                       body[len - 1] == ' ' || body[len - 1] == '\0' || body[len - 1] == '/')) {
        body[--len] = '\0';
    }
    int rc = 0;
    if (len >= 2 && body[0] == '/' && len < cap) {
        memcpy(out, body, len + 1);
        rc = 1;
    }
    free(body);
    return rc;
}

static int find_installed_copy(const self_update_env_t *env, const char *title,
                               char *out_path, size_t path_cap,
                               char *out_ver, size_t ver_cap,
                               char *err, size_t err_cap)
{
    char src[K_PATH];
    int mounted = mounted_source(env, title, src, sizeof src);
    if (mounted < 0) {
        snprintf(err, err_cap, "The app is installed as an image; replace the image manually");
        return -1;
    }
    if (mounted > 0) {
        char id[16], ver[24];
        if (path_kind(src) == KIND_DIR && read_param_json(src, id, ver) &&
            strcmp(id, title) == 0) {
            snprintf(out_path, path_cap, "%s", src);
            snprintf(out_ver, ver_cap, "%s", ver);
            return 1;
        }
    }
    int found = 0;
    const char *const *roots = env->roots ? env->roots : nuvio_webui_scan_roots;
    for (size_t r = 0; roots[r]; ++r) {
        if (path_kind(roots[r]) != KIND_DIR) continue;
        DIR *dir = opendir(roots[r]);
        if (!dir) {
            snprintf(err, err_cap, "Could not scan installed app folders");
            return -1;
        }
        struct dirent *de;
        size_t seen = 0;
        while ((de = readdir(dir)) != NULL) {
            if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
            if (++seen > K_CHILDREN) break;
            char folder[K_PATH], id[16], ver[24];
            if (!join_path(folder, sizeof folder, roots[r], de->d_name)) continue;
            if (path_kind(folder) != KIND_DIR || !read_param_json(folder, id, ver) ||
                strcmp(id, title) != 0)
                continue;
            if (found > 0 && strcmp(out_path, folder) == 0) continue;
            ++found;
            if (found == 1) {
                snprintf(out_path, path_cap, "%s", folder);
                snprintf(out_ver, ver_cap, "%s", ver);
            }
        }
        closedir(dir);
    }
    if (found == 0) {
        snprintf(err, err_cap, "The app folder was not found; image installs cannot self-update");
        return -1;
    }
    if (found > 1) {
        snprintf(err, err_cap, "More than one copy of the app is installed");
        return -1;
    }
    return 1;
}

static bool match_drive(const self_update_env_t *env, const char *target, char *out, size_t cap)
{
    const char *const *drives = env->drives ? env->drives : K_DEFAULT_DRIVES;
    for (size_t i = 0; drives[i]; ++i) {
        size_t n = strlen(drives[i]);
        if (strlen(target) > n && memcmp(target, drives[i], n) == 0 && target[n] == '/') {
            if (n + 1 > cap) return false;
            memcpy(out, drives[i], n + 1);
            return true;
        }
    }
    return false;
}

static bool same_filesystem(const char *a, const char *b)
{
    struct stat sa, sb;
    return stat(a, &sa) == 0 && stat(b, &sb) == 0 && sa.st_dev == sb.st_dev;
}

static int title_running(const char *sandboxes, const char *title)
{
    if (!valid_title_id(title) || !sandboxes || !sandboxes[0]) return -1;
    DIR *dir = opendir(sandboxes);
    if (dir) {
        struct dirent *de;
        int running = 0;
        while ((de = readdir(dir)) != NULL) {
            if (strlen(de->d_name) > 10 && de->d_name[9] == '_' &&
                memcmp(de->d_name, title, 9) == 0) {
                running = 1;
                break;
            }
        }
        closedir(dir);
        return running;
    }
    char probe[K_PATH];
    if (snprintf(probe, sizeof probe, "%s/%s_000", sandboxes, title) >= (int)sizeof probe)
        return -1;
    return path_kind(probe) == KIND_ABSENT ? -1 : 1;
}

typedef struct {
    char **items;
    size_t count;
} name_list_t;

static void name_list_free(name_list_t *l)
{
    for (size_t i = 0; i < l->count; ++i) free(l->items[i]);
    free(l->items);
    l->items = NULL;
    l->count = 0;
}

static bool name_list_read(const char *folder, name_list_t *out)
{
    memset(out, 0, sizeof *out);
    DIR *dir = opendir(folder);
    if (!dir) return false;
    size_t cap = 32;
    out->items = (char **)malloc(cap * sizeof(char *));
    if (!out->items) {
        closedir(dir);
        return false;
    }
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
        if (out->count >= K_CHILDREN) {
            closedir(dir);
            name_list_free(out);
            return false;
        }
        if (out->count == cap) {
            cap *= 2;
            char **grown = (char **)realloc(out->items, cap * sizeof(char *));
            if (!grown) {
                closedir(dir);
                name_list_free(out);
                return false;
            }
            out->items = grown;
        }
        out->items[out->count] = strdup(de->d_name);
        if (!out->items[out->count]) {
            closedir(dir);
            name_list_free(out);
            return false;
        }
        ++out->count;
    }
    closedir(dir);
    return true;
}

static bool name_list_has(const name_list_t *l, const char *name)
{
    for (size_t i = 0; i < l->count; ++i) {
        if (strcmp(l->items[i], name) == 0) return true;
    }
    return false;
}

static bool swap_entries(const char *target, const char *staged, const char *backup)
{
    name_list_t present = {0}, incoming = {0};
    if (!name_list_read(target, &present) || !name_list_read(staged, &incoming) ||
        incoming.count == 0 || mkdir(backup, 0755) != 0) {
        name_list_free(&present);
        name_list_free(&incoming);
        return false;
    }
    char **old_names = (char **)calloc(present.count + 1, sizeof(char *));
    size_t old_count = 0;
    if (!old_names) {
        name_list_free(&present);
        name_list_free(&incoming);
        rmdir(backup);
        return false;
    }
    for (size_t i = 0; i < present.count; ++i) {
        if (name_list_has(&incoming, present.items[i]))
            old_names[old_count++] = present.items[i];
    }

    size_t moved = 0, placed = 0;
    bool ok = true;
    for (; ok && moved < old_count; ++moved) {
        char a[K_PATH], b[K_PATH];
        ok = join_path(a, sizeof a, target, old_names[moved]) &&
             join_path(b, sizeof b, backup, old_names[moved]) &&
             rename(a, b) == 0;
    }
    if (!ok) --moved;
    for (; ok && placed < incoming.count; ++placed) {
        char a[K_PATH], b[K_PATH];
        ok = join_path(a, sizeof a, staged, incoming.items[placed]) &&
             join_path(b, sizeof b, target, incoming.items[placed]) &&
             rename(a, b) == 0;
    }
    if (!ok && placed > 0) --placed;

    if (ok) {
        (void)sync_dir(target);
        free(old_names);
        name_list_free(&present);
        name_list_free(&incoming);
        return true;
    }
    for (size_t i = 0; i < placed; ++i) {
        char a[K_PATH], b[K_PATH];
        if (join_path(a, sizeof a, target, incoming.items[i]) &&
            join_path(b, sizeof b, staged, incoming.items[i]))
            (void)rename(a, b);
    }
    for (size_t i = 0; i < moved; ++i) {
        char a[K_PATH], b[K_PATH];
        if (join_path(a, sizeof a, backup, old_names[i]) &&
            join_path(b, sizeof b, target, old_names[i]))
            (void)rename(a, b);
    }
    (void)rmdir(backup);
    (void)sync_dir(target);
    free(old_names);
    name_list_free(&present);
    name_list_free(&incoming);
    return false;
}

static void refresh_registered(const self_update_env_t *env, const char *title, const char *target)
{
    if (!env->registered || !env->registered[0]) return;
    char src_sys[K_PATH];
    if (!join_path(src_sys, sizeof src_sys, target, "sce_sys")) return;
    name_list_t files = {0};
    if (!name_list_read(src_sys, &files)) return;
    char app[K_PATH], meta[K_PATH], app_sys[K_PATH], icon_src[K_PATH], icon_dst[K_PATH];
    if (snprintf(app, sizeof app, "%s/app/%s", env->registered, title) < (int)sizeof app &&
        snprintf(meta, sizeof meta, "%s/appmeta/%s", env->registered, title) < (int)sizeof meta &&
        join_path(app_sys, sizeof app_sys, app, "sce_sys")) {
        const char *dests[2] = {meta, app_sys};
        for (int d = 0; d < 2; ++d) {
            if (path_kind(dests[d]) != KIND_DIR) continue;
            for (size_t i = 0; i < files.count; ++i) {
                char from[K_PATH], to[K_PATH];
                if (join_path(from, sizeof from, src_sys, files.items[i]) &&
                    path_kind(from) == KIND_FILE &&
                    join_path(to, sizeof to, dests[d], files.items[i]))
                    (void)copy_file_atomic(from, to);
            }
        }
        if (join_path(icon_src, sizeof icon_src, src_sys, "icon0.png") &&
            join_path(icon_dst, sizeof icon_dst, app, "icon0.png") &&
            path_kind(icon_dst) == KIND_FILE)
            (void)copy_file_atomic(icon_src, icon_dst);
    }
    name_list_free(&files);
}

static bool replace_json_field(char **body_ptr, const char *key, const char *value)
{
    size_t at = 0, len = 0;
    if (!json_string_span(*body_ptr, key, &at, &len)) return false;
    size_t old_total = strlen(*body_ptr);
    size_t vlen = strlen(value);
    size_t next_total = old_total - len + vlen;
    char *next = (char *)malloc(next_total + 1);
    if (!next) return false;
    memcpy(next, *body_ptr, at);
    memcpy(next + at, value, vlen);
    memcpy(next + at + vlen, *body_ptr + at + len, old_total - (at + len) + 1);
    free(*body_ptr);
    *body_ptr = next;
    return true;
}

static void update_store_receipt(const self_update_env_t *env, const char *title,
                                 const char *target, const char *installed,
                                 const char *staged_ver, const char *label,
                                 const char *digest)
{
    if (!env->store_receipts || !env->store_receipts[0]) return;
    char path[K_PATH], tmp[K_PATH];
    if (snprintf(path, sizeof path, "%s/%s.json", env->store_receipts, title) >= (int)sizeof path ||
        snprintf(tmp, sizeof tmp, "%s.tmp", path) >= (int)sizeof tmp)
        return;
    char *body = NULL;
    size_t len = 0;
    if (path_kind(path) != KIND_FILE || !read_small(path, 16384, &body, &len)) return;

    const char *slash = strrchr(target, '/');
    if (!slash || slash == target) {
        free(body);
        return;
    }
    size_t plen = (size_t)(slash - target);
    char loc[K_PATH], rec_ver[24];
    bool cmp_ok = false;
    if (!json_read_string(body, "location", loc, sizeof loc) ||
        strlen(loc) != plen || memcmp(loc, target, plen) != 0 ||
        !json_read_string(body, "contentVersion", rec_ver, sizeof rec_ver) ||
        compare_content_version(rec_ver, installed, &cmp_ok) > 0 || !cmp_ok) {
        free(body);
        return;
    }

    time_t now_t = time(NULL);
    struct tm gmt;
    gmtime_r(&now_t, &gmt);
    char iso[40];
    snprintf(iso, sizeof iso, "%04d-%02d-%02dT%02d:%02d:%02dZ",
             gmt.tm_year + 1900, gmt.tm_mon + 1, gmt.tm_mday,
             gmt.tm_hour, gmt.tm_min, gmt.tm_sec);
    char lower[65];
    for (int i = 0; i < 64; ++i) lower[i] = (char)tolower((unsigned char)digest[i]);
    lower[64] = '\0';

    bool ok = replace_json_field(&body, "contentVersion", staged_ver) &&
              replace_json_field(&body, "releaseTag", label) &&
              replace_json_field(&body, "sha256", lower) &&
              replace_json_field(&body, "installedAt", iso);
    if (ok) {
        int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0644);
        if (fd >= 0) {
            size_t blen = strlen(body), done = 0;
            while (ok && done < blen) {
                ssize_t w = write(fd, body + done, blen - done);
                if (w < 0 && errno == EINTR) continue;
                if (w <= 0) ok = false;
                else done += (size_t)w;
            }
            ok = ok && fsync(fd) == 0;
            ok = close(fd) == 0 && ok;
            ok = ok && rename(tmp, path) == 0;
            if (!ok) unlink(tmp);
            else (void)sync_dir(env->store_receipts);
        }
    }
    free(body);
}

/* ---- PSU1 session ---- */

typedef struct {
    self_update_env_t env;
    self_update_io_t io;
    pthread_mutex_t out_mx;
    atomic_int refs;
    atomic_bool cancelled;
    atomic_bool apply;
    atomic_bool closed;
    atomic_bool done;
    atomic_bool unpacking;
    atomic_uint_least64_t written;
    uint64_t to_unpack;
} upd_session_t;

static void sess_unref(upd_session_t *s)
{
    if (atomic_fetch_sub(&s->refs, 1) == 1) {
        pthread_mutex_destroy(&s->out_mx);
        free(s);
    }
}

static void sess_log(const upd_session_t *s, const char *msg)
{
    if (s->env.log) s->env.log(s->env.user, msg);
}

static void sess_sleep(const upd_session_t *s, unsigned ms)
{
    if (s->env.sleep_ms) {
        s->env.sleep_ms(s->env.user, ms);
    } else {
        struct timespec ts;
        ts.tv_sec = (time_t)(ms / 1000u);
        ts.tv_nsec = (long)(ms % 1000u) * 1000000L;
        nanosleep(&ts, NULL);
    }
}

static bool sess_say(upd_session_t *s, const char *line)
{
    pthread_mutex_lock(&s->out_mx);
    size_t len = strlen(line), done = 0;
    bool ok = true;
    while (done < len) {
        long w = s->io.write(s->io.user, line + done, len - done);
        if (w <= 0) {
            ok = false;
            break;
        }
        done += (size_t)w;
    }
    pthread_mutex_unlock(&s->out_mx);
    return ok;
}

static bool sess_read_exact(const upd_session_t *s, void *buf, size_t len)
{
    uint8_t *p = (uint8_t *)buf;
    size_t done = 0;
    while (done < len) {
        long n = s->io.read(s->io.user, p + done, len - done);
        if (n <= 0) return false;
        done += (size_t)n;
    }
    return true;
}

static bool sess_read_line(upd_session_t *s, char *out, size_t cap, bool retry_timeout)
{
    size_t n = 0;
    for (;;) {
        char c = 0;
        errno = 0;
        long r = s->io.read(s->io.user, &c, 1);
        if (r < 0 && retry_timeout && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            if (atomic_load(&s->done)) return false;
            continue;
        }
        if (r <= 0) return false;
        if (c == '\n') {
            out[n] = '\0';
            return true;
        }
        if (n + 1 >= cap || n >= SELF_UPDATE_LINE) return false;
        out[n++] = c;
    }
}

static void *listener_thread(void *arg)
{
    upd_session_t *s = (upd_session_t *)arg;
    char line[SELF_UPDATE_LINE + 2];
    while (sess_read_line(s, line, sizeof line, true)) {
        if (strcmp(line, "apply") == 0) {
            atomic_store(&s->apply, true);
        } else if (!atomic_load(&s->apply)) {
            atomic_store(&s->cancelled, true);
        }
    }
    if (!atomic_load(&s->apply)) atomic_store(&s->cancelled, true);
    atomic_store(&s->closed, true);
    sess_unref(s);
    return NULL;
}

static void *reporter_thread(void *arg)
{
    upd_session_t *s = (upd_session_t *)arg;
    while (atomic_load(&s->unpacking)) {
        char line[96];
        snprintf(line, sizeof line, "p %llu %llu\n",
                 (unsigned long long)atomic_load(&s->written),
                 (unsigned long long)s->to_unpack);
        (void)sess_say(s, line);
        sess_sleep(s, 200);
    }
    return NULL;
}

static bool receive_archive(upd_session_t *s, const char *path, uint64_t expected_size,
                            const char *digest_hex, char *err, size_t err_cap)
{
    snprintf(err, err_cap, "The download could not be saved");
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0) return false;
    uint8_t *piece = (uint8_t *)malloc(SELF_UPDATE_PIECE);
    if (!piece) {
        close(fd);
        return false;
    }
    uint64_t limit = expected_size ? expected_size : SELF_UPDATE_MAX_ARCHIVE;
    sha256_ctx hash;
    sha256_init(&hash);
    uint64_t received = 0;
    bool complete = false, saved = true, connected = true;

    for (;;) {
        uint8_t hdr[4];
        if (!sess_read_exact(s, hdr, 4)) {
            connected = false;
            break;
        }
        uint32_t len = rd32(hdr);
        if (len == 0) {
            complete = true;
            break;
        }
        if (len > SELF_UPDATE_PIECE || len > limit - received) {
            snprintf(err, err_cap, "The download is larger than expected");
            break;
        }
        if (!sess_read_exact(s, piece, len)) {
            connected = false;
            break;
        }
        sha256_update(&hash, piece, len);
        received += len;
        for (size_t done = 0; saved && done < len;) {
            ssize_t w = write(fd, piece + done, len - done);
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) saved = false;
            else done += (size_t)w;
        }
        if (!saved) break;
    }
    free(piece);
    saved = saved && fsync(fd) == 0;
    saved = close(fd) == 0 && saved;
    if (!connected) {
        atomic_store(&s->cancelled, true);
        snprintf(err, err_cap, "Cancelled");
        return false;
    }
    if (!complete || !saved) return false;
    uint8_t digest[32];
    sha256_final(&hash, digest);
    if ((expected_size && received != expected_size) || !digest_matches_hex(digest, digest_hex)) {
        snprintf(err, err_cap, "The download checksum does not match the release");
        return false;
    }
    err[0] = '\0';
    return true;
}

int self_update_run(const self_update_env_t *env, const self_update_io_t *io)
{
    upd_session_t *s = (upd_session_t *)calloc(1, sizeof *s);
    if (!s) return 1;
    s->env = *env;
    s->io = *io;
    pthread_mutex_init(&s->out_mx, NULL);
    atomic_init(&s->refs, 1);

    char magic[SELF_UPDATE_LINE + 2], verb[SELF_UPDATE_LINE + 2];
    char title[SELF_UPDATE_LINE + 2], installed[SELF_UPDATE_LINE + 2];
    char available[SELF_UPDATE_LINE + 2], size_text[SELF_UPDATE_LINE + 2];
    char digest[SELF_UPDATE_LINE + 2], raw_name[SELF_UPDATE_LINE + 2];
    char raw_label[SELF_UPDATE_LINE + 2];

    int rc = 1;
    char base[K_PATH] = {0}, work[K_PATH] = {0};
    bool has_work = false;
    pthread_t listener;
    bool listener_started = false;

    if (!sess_read_line(s, magic, sizeof magic, false) || strcmp(magic, SELF_UPDATE_MAGIC) != 0 ||
        !sess_read_line(s, verb, sizeof verb, false) ||
        !sess_read_line(s, title, sizeof title, false) ||
        !sess_read_line(s, installed, sizeof installed, false) ||
        !sess_read_line(s, available, sizeof available, false) ||
        !sess_read_line(s, size_text, sizeof size_text, false) ||
        !sess_read_line(s, digest, sizeof digest, false) ||
        !sess_read_line(s, raw_name, sizeof raw_name, false) ||
        !sess_read_line(s, raw_label, sizeof raw_label, false)) {
        goto done;
    }

    char *end = NULL;
    errno = 0;
    unsigned long long size = strtoull(size_text, &end, 10);
    unsigned tmp_ver[3];
    bool avail_any = (strcmp(available, "*") == 0);
    bool cmp_ok = false;
    bool ver_ok = parse_content_version(installed, tmp_ver) &&
                  (avail_any ||
                   (compare_content_version(available, installed, &cmp_ok) > 0 && cmp_ok));
    if (strcmp(verb, "update") != 0 || !valid_title_id(title) || !ver_ok ||
        !valid_hex64(digest) || !size_text[0] || errno || *end != '\0' ||
        size > SELF_UPDATE_MAX_ARCHIVE) {
        (void)sess_say(s, "fail The update request was refused\n");
        goto done;
    }

    char name[68], label[44];
    sanitize_shown(raw_name, 64, title, name, sizeof name);
    sanitize_shown(raw_label, 40, avail_any ? title : available, label, sizeof label);

    char target[K_PATH], found_ver[24], err[192];
    err[0] = '\0';
    if (find_installed_copy(&s->env, title, target, sizeof target,
                            found_ver, sizeof found_ver, err, sizeof err) <= 0) {
        char msg[224];
        snprintf(msg, sizeof msg, "fail %s\n", err);
        (void)sess_say(s, msg);
        goto done;
    }
    if (strcmp(found_ver, installed) != 0) {
        (void)sess_say(s, "fail The installed files are not the running version\n");
        goto done;
    }
    char drive[K_PATH];
    if (!match_drive(&s->env, target, drive, sizeof drive)) {
        (void)sess_say(s, "fail The app is installed on an unsupported drive\n");
        goto done;
    }
    char archive[K_PATH], staged[K_PATH], backup[K_PATH];
    if (!join_path(base, sizeof base, drive, "self-update") ||
        !join_path(work, sizeof work, base, title) ||
        !join_path(archive, sizeof archive, work, "update.zip") ||
        !join_path(staged, sizeof staged, work, "staged") ||
        !join_path(backup, sizeof backup, work, "backup")) {
        (void)sess_say(s, "fail Work path is too long\n");
        goto done;
    }
    has_work = true;
    if (!remove_tree(work) || !make_dir_one(base) || !make_dir_one(work) ||
        !same_filesystem(target, work)) {
        (void)sess_say(s, "fail Could not create update work folder\n");
        goto done;
    }
    uint64_t free_bytes = 0;
    if (s->env.space && s->env.space(s->env.user, work, &free_bytes) &&
        free_bytes < size + K_DOWNLOAD_MARGIN) {
        (void)sess_say(s, "fail Not enough free space for the download\n");
        goto done;
    }
    sess_log(s, "starting staged update");
    if (!sess_say(s, "ready\n")) goto done;

    if (!receive_archive(s, archive, size, digest, err, sizeof err)) {
        if (!atomic_load(&s->cancelled)) {
            char msg[224];
            snprintf(msg, sizeof msg, "fail %s\n", err);
            (void)sess_say(s, msg);
        }
        goto done;
    }

    atomic_fetch_add(&s->refs, 1);
    if (pthread_create(&listener, NULL, listener_thread, s) != 0) {
        sess_unref(s);
        (void)sess_say(s, "fail Could not start helper listener\n");
        goto done;
    }
    pthread_detach(listener);
    listener_started = true;

    zip_manifest_t manifest;
    if (!inspect_zip(archive, title, &manifest, err, sizeof err)) {
        if (!atomic_load(&s->cancelled)) {
            char msg[224];
            snprintf(msg, sizeof msg, "fail %s\n", err);
            (void)sess_say(s, msg);
        }
        goto done;
    }
    if (s->env.space && s->env.space(s->env.user, work, &free_bytes) &&
        free_bytes < manifest.total_unpacked + K_UNPACK_MARGIN) {
        zip_manifest_free(&manifest);
        if (!atomic_load(&s->cancelled))
            (void)sess_say(s, "fail Not enough free space to unpack the update\n");
        goto done;
    }

    s->to_unpack = manifest.total_unpacked;
    atomic_store(&s->unpacking, true);
    pthread_t reporter;
    bool reporting = (pthread_create(&reporter, NULL, reporter_thread, s) == 0);
    bool unpacked = extract_zip(archive, &manifest, staged, &s->cancelled,
                                &s->written, err, sizeof err);
    atomic_store(&s->unpacking, false);
    if (reporting) pthread_join(reporter, NULL);
    uint64_t total_unpacked = manifest.total_unpacked;
    zip_manifest_free(&manifest);
    if (!unpacked) {
        if (!atomic_load(&s->cancelled)) {
            char msg[224];
            snprintf(msg, sizeof msg, "fail %s\n", err[0] ? err : "Could not unpack update");
            (void)sess_say(s, msg);
        }
        goto done;
    }
    (void)unlink(archive);

    if (!open_permissions_depth(staged, 0)) {
        if (!atomic_load(&s->cancelled))
            (void)sess_say(s, "fail Could not prepare staged file permissions\n");
        goto done;
    }

    char staged_title[16], staged_ver[24];
    bool staged_cmp_ok = false;
    bool staged_newer = false;
    if (read_param_json(staged, staged_title, staged_ver) &&
        strcmp(staged_title, title) == 0) {
        staged_newer = compare_content_version(staged_ver, installed, &staged_cmp_ok) > 0 &&
                       staged_cmp_ok &&
                       (avail_any || strcmp(staged_ver, available) == 0);
    }
    if (!staged_newer) {
        if (!atomic_load(&s->cancelled))
            (void)sess_say(s, "fail Staged package version is not newer than installed\n");
        goto done;
    }

    char prog[96];
    snprintf(prog, sizeof prog, "p %llu %llu\n",
             (unsigned long long)total_unpacked, (unsigned long long)total_unpacked);
    (void)sess_say(s, prog);
    if (!sess_say(s, "staged\n")) goto done;

    while (!atomic_load(&s->apply)) {
        if (atomic_load(&s->cancelled)) goto done;
        sess_sleep(s, 50);
    }
    (void)sess_say(s, "applying\n");

    unsigned waited = 0;
    unsigned max_wait = s->env.exit_wait_ms ? s->env.exit_wait_ms : 60000u;
    while (title_running(s->env.sandboxes, title) != 0) {
        if (waited >= max_wait) {
            sess_log(s, "app did not close before timeout; nothing changed");
            if (s->env.notify) {
                char note[192];
                snprintf(note, sizeof note, "%s was not updated: it did not close.", name);
                s->env.notify(s->env.user, note);
            }
            goto done;
        }
        sess_sleep(s, 250);
        waited += 250;
    }
    sess_sleep(s, s->env.settle_ms ? s->env.settle_ms : 1000u);

    if (!swap_entries(target, staged, backup)) {
        sess_log(s, "atomic swap failed; target preserved");
        if (s->env.notify) {
            char note[192];
            snprintf(note, sizeof note, "%s was not updated: files could not be replaced.", name);
            s->env.notify(s->env.user, note);
        }
        goto done;
    }
    refresh_registered(&s->env, title, target);
    update_store_receipt(&s->env, title, target, installed, staged_ver, label, digest);
    sess_log(s, "update applied");
    if (s->env.notify) {
        char note[192];
        snprintf(note, sizeof note, "%s was updated to %s. Open it again.", name, label);
        s->env.notify(s->env.user, note);
    }
    rc = 0;

done:
    atomic_store(&s->done, true);
    if (has_work) {
        (void)remove_tree(work);
        (void)rmdir(base);
    }
    (void)listener_started;
    sess_unref(s);
    return rc;
}

#ifndef SELF_UPDATE_LIBRARY
typedef struct {
    uint8_t reserved[45];
    char message[3075];
} ps5_notification_t;

static void ps5_notify(void *user, const char *message)
{
    (void)user;
    static ps5_notification_t req;
    memset(&req, 0, sizeof req);
    snprintf(req.message, sizeof req.message, "%s", message);
    (void)sceKernelSendNotificationRequest(0, &req, sizeof req, 0);
}

static int ps5_space(void *user, const char *path, uint64_t *bytes)
{
    (void)user;
    struct statfs info;
    if (statfs(path, &info) != 0 || info.f_bavail < 0) return 0;
    *bytes = (uint64_t)info.f_bavail * (uint64_t)info.f_bsize;
    return 1;
}

static void ps5_log(void *user, const char *line)
{
    (void)user;
    char buf[256];
    snprintf(buf, sizeof buf, "[nuvio-self-update] %s", line);
    (void)klog_puts(buf);
}

static long fd_read_cb(void *user, void *data, size_t size)
{
    int fd = (int)(intptr_t)user;
    for (;;) {
        ssize_t n = read(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        return (long)n;
    }
}

static long fd_write_cb(void *user, const void *data, size_t size)
{
    int fd = (int)(intptr_t)user;
    for (;;) {
        ssize_t n = write(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        return (long)n;
    }
}

/* Connect back to the app's ephemeral loopback listener recorded in
 * SELF_UPDATE_RENDEZVOUS_PATH, so loaders that read until EOF work. */
static int open_rendezvous(void)
{
    char *body = NULL;
    size_t len = 0;
    if (!read_small(SELF_UPDATE_RENDEZVOUS_PATH, 256, &body, &len)) return -1;
    (void)unlink(SELF_UPDATE_RENDEZVOUS_PATH);
    unsigned port = 0;
    char nonce[64];
    int parsed = sscanf(body, "%u %63s", &port, nonce);
    free(body);
    if (parsed != 2 || port < 1024 || port > 65535 || strlen(nonce) != 32) return -1;

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct timeval tv = {60, 0};
    (void)setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    (void)setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
#ifdef __FreeBSD__
    addr.sin_len = sizeof addr;
#endif
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr) != 0) {
        close(fd);
        return -1;
    }
    char hello[96];
    int hn = snprintf(hello, sizeof hello, "HELLO %s\n", nonce);
    if (hn <= 0 || fd_write_cb((void *)(intptr_t)fd, hello, (size_t)hn) != hn) {
        close(fd);
        return -1;
    }
    return fd;
}

static long stdout_write_cb(void *user, const void *data, size_t size)
{
    (void)user;
    return fd_write_cb((void *)(intptr_t)STDOUT_FILENO, data, size);
}

int main(void)
{
    signal(SIGPIPE, SIG_IGN);
    self_update_env_t env;
    memset(&env, 0, sizeof env);
    env.roots = nuvio_webui_scan_roots;
    env.drives = K_DEFAULT_DRIVES;
    env.registered = "/user";
    env.sandboxes = "/mnt/sandbox";
    env.store_receipts = "/data/prosperostore/installed";
    env.exit_wait_ms = 60000u;
    env.settle_ms = 1000u;
    env.space = ps5_space;
    env.notify = ps5_notify;
    env.log = ps5_log;

    if (helper_loader_channel_ready()) {
        self_update_io_t io = {stdin_read_cb, stdout_write_cb, (void *)(intptr_t)STDIN_FILENO};
        return self_update_run(&env, &io);
    }

    int sock = open_rendezvous();
    if (sock >= 0) {
        self_update_io_t io = {fd_read_cb, fd_write_cb, (void *)(intptr_t)sock};
        int rc = self_update_run(&env, &io);
        shutdown(sock, SHUT_RDWR);
        close(sock);
        return rc;
    }
    /* Direct stdio PSU1 when the loader connection is already at end of file. */
    self_update_io_t io = {stdin_read_cb, stdout_write_cb, (void *)(intptr_t)STDIN_FILENO};
    return self_update_run(&env, &io);
}
#endif

#ifdef SELF_UPDATE_CHANNEL_PROBE
int main(void)
{
    return helper_loader_channel_ready() ? 0 : 2;
}
#endif

