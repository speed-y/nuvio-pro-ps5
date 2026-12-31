/* Included in evo_webui.c. Native PS5 in-app self-update worker and endpoints.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Sends /app0/self-updater.elf to the loopback ELF loader and keeps that
 * connection open, the same way ProsperoStore talks to its helper. A
 * section-bounded loader starts the helper and leaves the socket as stdin and
 * stdout. If the helper does not announce itself, the transfer half-closes for
 * loaders that read until EOF and the helper connects back through a one-time
 * rendezvous file. The verified release ZIP then streams over PSU1, and the
 * app requests a clean GPU-drained exit once the helper confirms "applying".
 */
#include "ps5_self_update_protocol.h"
#include "cJSON.h"

#ifndef SELF_UPDATE_HOST_TEST
#include <libavformat/avio.h>
#include <libavutil/dict.h>
#include <libavutil/error.h>
#include <libavutil/time.h>
#endif
#include <openssl/evp.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifndef SELF_UPDATE_URL_PREFIX
#define SELF_UPDATE_URL_PREFIX "https://github.com/speed-y/nuvio-pro-ps5/releases/download/"
#endif

#ifndef SELF_UPDATE_URL_SUFFIX
#define SELF_UPDATE_URL_SUFFIX "/PPSA99996.zip"
#endif

#ifndef SELF_UPDATE_TITLE_ID
#define SELF_UPDATE_TITLE_ID "PPSA99996"
#endif

#ifndef SELF_UPDATE_PR_CHANNEL
#define SELF_UPDATE_PR_CHANNEL 0
#endif

#ifndef SELF_UPDATE_TOKEN_PATH
#define SELF_UPDATE_TOKEN_PATH "/data/nuvio/github.token"
#endif

#ifndef SELF_UPDATE_ASSET_URL_PREFIX
#define SELF_UPDATE_ASSET_URL_PREFIX "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/"
#endif

#ifndef SELF_UPDATE_RELEASES_URL
#define SELF_UPDATE_RELEASES_URL "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases?per_page=100"
#endif

#ifndef SELF_UPDATE_APP_NAME
#define SELF_UPDATE_APP_NAME "Nuvio Pro"
#endif

#ifndef SELF_UPDATE_MIN_BYTES
#define SELF_UPDATE_MIN_BYTES SELF_UPDATE_MIN_ARCHIVE
#endif

static pthread_mutex_t s_upd_mx = PTHREAD_MUTEX_INITIALIZER;
static int s_upd_active = 0;
static int s_upd_cancel = 0;
static int s_upd_apply_req = 0;
static int s_upd_blocked = 0;
static int s_upd_exit_requested = 0;
static const char *s_upd_phase = "idle";
static uint64_t s_upd_done = 0;
static uint64_t s_upd_total = 0;
static char s_upd_error[192];

typedef struct {
    char url[512];
    char sha256[65];
    char version[40];
    char content_version[16];
    char installed_version[16];
    uint64_t size;
} upd_job_req_t;

static upd_job_req_t s_upd_req;

static int64_t upd_now_ms(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void upd_set_state(const char *phase, uint64_t done, uint64_t total, const char *err)
{
    pthread_mutex_lock(&s_upd_mx);
    s_upd_phase = phase;
    s_upd_done = done;
    s_upd_total = total;
    if (err) snprintf(s_upd_error, sizeof s_upd_error, "%s", err);
    else if (strcmp(phase, "failed") != 0) s_upd_error[0] = '\0';
    pthread_mutex_unlock(&s_upd_mx);
}

static int upd_is_cancelled(void)
{
    pthread_mutex_lock(&s_upd_mx);
    int c = s_upd_cancel;
    pthread_mutex_unlock(&s_upd_mx);
    return c;
}

static int upd_valid_hex64(const char *s)
{
    if (!s || strlen(s) != 64) return 0;
    for (size_t i = 0; i < 64; ++i) {
        if (!isxdigit((unsigned char)s[i])) return 0;
    }
    return 1;
}

static int upd_valid_url(const char *url)
{
    if (!url) return 0;
    size_t len = strlen(url);
    if (len == 0 || len >= sizeof s_upd_req.url) return 0;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = (unsigned char)url[i];
        if (c <= 0x20 || c >= 0x7f) return 0;
    }
#if SELF_UPDATE_PR_CHANNEL
    size_t plen = strlen(SELF_UPDATE_ASSET_URL_PREFIX);
    if (len <= plen || strncmp(url, SELF_UPDATE_ASSET_URL_PREFIX, plen) != 0) return 0;
    for (size_t i = plen; i < len; ++i) {
        if (url[i] < '0' || url[i] > '9') return 0;
    }
    return 1;
#else
    size_t plen = strlen(SELF_UPDATE_URL_PREFIX);
    size_t slen = strlen(SELF_UPDATE_URL_SUFFIX);
    if (len <= plen + slen) return 0;
    if (strncmp(url, SELF_UPDATE_URL_PREFIX, plen) != 0) return 0;
    if (strcmp(url + len - slen, SELF_UPDATE_URL_SUFFIX) != 0) return 0;
    return 1;
#endif
}

#if SELF_UPDATE_PR_CHANNEL
static int upd_read_token(char *out, size_t cap)
{
    out[0] = '\0';
    int fd = open(SELF_UPDATE_TOKEN_PATH, O_RDONLY);
    if (fd < 0) return 0;
    char buf[256];
    ssize_t n = read(fd, buf, sizeof buf - 1);
    char extra = 0;
    ssize_t more = n > 0 ? read(fd, &extra, 1) : 0;
    close(fd);
    if (n <= 0 || more > 0) {
        memset(buf, 0, sizeof buf);
        return 0;
    }
    buf[n] = '\0';
    size_t start = 0;
    while (buf[start] == ' ' || buf[start] == '\n' || buf[start] == '\r' || buf[start] == '\t') start++;
    size_t end = strlen(buf + start);
    while (end > 0) {
        unsigned char c = (unsigned char)buf[start + end - 1];
        if (c != ' ' && c != '\n' && c != '\r' && c != '\t') break;
        end--;
    }
    if (end < 20 || end >= cap) {
        memset(buf, 0, sizeof buf);
        return 0;
    }
    for (size_t i = 0; i < end; ++i) {
        unsigned char c = (unsigned char)buf[start + i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || c == '_')) {
            memset(buf, 0, sizeof buf);
            return 0;
        }
    }
    memcpy(out, buf + start, end);
    out[end] = '\0';
    memset(buf, 0, sizeof buf);
    return 1;
}
#endif

static int upd_valid_content_version(const char *s)
{
    if (!s || !s[0] || strlen(s) >= 16) return 0;
    unsigned a = 0, b = 0, c = 0;
    int n = 0;
    return sscanf(s, "%u.%u.%u%n", &a, &b, &c, &n) == 3 && n > 0 && s[n] == '\0' &&
           a <= 999 && b <= 999 && c <= 999;
}

static int upd_read_installed_version(char out[16])
{
    out[0] = '\0';
    int fd = open(SELF_UPDATE_PARAM_PATH, O_RDONLY);
    if (fd < 0) return 0;
    char buf[8192];
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = '\0';
    cJSON *root = cJSON_ParseWithLength(buf, (size_t)n + 1);
    if (!root) return 0;
    const cJSON *tid = cJSON_GetObjectItemCaseSensitive(root, "titleId");
    const cJSON *cv = cJSON_GetObjectItemCaseSensitive(root, "contentVersion");
    int ok = cJSON_IsString(tid) && tid->valuestring &&
             strcmp(tid->valuestring, SELF_UPDATE_TITLE_ID) == 0 &&
             cJSON_IsString(cv) && cv->valuestring &&
             upd_valid_content_version(cv->valuestring);
    if (ok) snprintf(out, 16, "%s", cv->valuestring);
    cJSON_Delete(root);
    return ok;
}

static int upd_helper_present(void)
{
    struct stat st;
    return stat(SELF_UPDATE_HELPER_PATH, &st) == 0 && S_ISREG(st.st_mode) &&
           st.st_size > 0 && st.st_size <= (4 * 1024 * 1024);
}

static int upd_poll_fd(int fd, short events, int timeout_ms, int check_cancel)
{
    int64_t deadline = upd_now_ms() + timeout_ms;
    for (;;) {
        if (check_cancel && upd_is_cancelled()) return -2;
        int64_t now = upd_now_ms();
        if (now >= deadline) return -1;
        int wait = (int)(deadline - now);
        if (check_cancel && wait > 100) wait = 100;
        struct pollfd pfd = {fd, events, 0};
        int rc = poll(&pfd, 1, wait);
        if (rc > 0) return 0;
        if (rc < 0 && errno != EINTR) return -1;
    }
}

static int upd_send_all(int fd, const void *data, size_t len, int timeout_ms, int check_cancel)
{
    const uint8_t *p = (const uint8_t *)data;
    size_t sent = 0;
    while (sent < len) {
        int prc = upd_poll_fd(fd, POLLOUT, timeout_ms, check_cancel);
        if (prc != 0) return prc;
        ssize_t n = send(fd, p + sent, len - sent, MSG_NOSIGNAL);
        if (n > 0) sent += (size_t)n;
        else if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) continue;
        else return -1;
    }
    return 0;
}

static int upd_recv_line(int fd, char *out, size_t cap, int timeout_ms, int check_cancel)
{
    size_t n = 0;
    for (;;) {
        int prc = upd_poll_fd(fd, POLLIN, timeout_ms, check_cancel);
        if (prc != 0) return prc;
        char c = 0;
        ssize_t r = recv(fd, &c, 1, 0);
        if (r == 1) {
            if (c == '\n') {
                out[n] = '\0';
                return 0;
            }
            if (n + 1 >= cap || n >= SELF_UPDATE_LINE) return -1;
            out[n++] = c;
        } else if (r < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
            continue;
        } else {
            return -1;
        }
    }
}

static int upd_make_nonce(char out[33])
{
    static uint64_t seq = 0;
    struct {
        struct timespec mono;
        struct timespec real;
        pid_t pid;
        uint64_t seq;
        uintptr_t stack_addr;
    } seed;
    memset(&seed, 0, sizeof seed);
    clock_gettime(CLOCK_MONOTONIC, &seed.mono);
    clock_gettime(CLOCK_REALTIME, &seed.real);
    seed.pid = getpid();
    seed.seq = ++seq;
    seed.stack_addr = (uintptr_t)&seed;

    uint8_t digest[32];
    unsigned int dlen = 0;
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    if (!ctx) return 0;
    int ok = EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) == 1 &&
             EVP_DigestUpdate(ctx, &seed, sizeof seed) == 1 &&
             EVP_DigestFinal_ex(ctx, digest, &dlen) == 1;
    EVP_MD_CTX_free(ctx);
    if (!ok) return 0;
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 16; ++i) {
        out[i * 2] = hex[digest[i] >> 4];
        out[i * 2 + 1] = hex[digest[i] & 15];
    }
    out[32] = '\0';
    return 1;
}

static int upd_write_rendezvous(uint16_t port, const char nonce[33])
{
    char tmp[512];
    snprintf(tmp, sizeof tmp, "%s.tmp", SELF_UPDATE_RENDEZVOUS_PATH);
    /* Ensure parent directory exists under /data. */
    char dir[512];
    snprintf(dir, sizeof dir, "%s", SELF_UPDATE_RENDEZVOUS_PATH);
    char *slash = strrchr(dir, '/');
    if (slash && slash != dir) {
        *slash = '\0';
        (void)mkdir(dir, 0777);
    }
    unlink(tmp);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL, 0666);
    if (fd < 0) return 0;
    char line[96];
    int n = snprintf(line, sizeof line, "%u %s\n", (unsigned)port, nonce);
    int ok = n > 0 && write(fd, line, (size_t)n) == n && fsync(fd) == 0;
    ok = close(fd) == 0 && ok;
    /* The helper runs outside the title sandbox. Mode 0777 avoids EACCES. */
    ok = ok && chmod(tmp, 0777) == 0;
    ok = ok && rename(tmp, SELF_UPDATE_RENDEZVOUS_PATH) == 0;
    if (!ok) unlink(tmp);
    return ok;
}

/* Send the helper ELF and return the open loader socket, or -1. */
static int upd_send_helper_to_loader(void)
{
    int pfd = open(SELF_UPDATE_HELPER_PATH, O_RDONLY);
    if (pfd < 0) return -1;
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (fd < 0) {
        close(pfd);
        return -1;
    }
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
#ifdef __FreeBSD__
    addr.sin_len = sizeof addr;
#endif
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)SELF_UPDATE_LOADER_PORT);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    int ok = 1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr) < 0) { /* connect-ok: nonblocking loopback, bounded poll below */
        if (errno != EINPROGRESS || upd_poll_fd(fd, POLLOUT, 5000, 1) != 0) {
            ok = 0;
        } else {
            int soerr = 0;
            socklen_t slen = sizeof soerr;
            if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &slen) != 0 || soerr != 0)
                ok = 0;
        }
    }
    if (ok) {
        uint8_t *buf = (uint8_t *)malloc(SELF_UPDATE_CHUNK);
        if (!buf) {
            ok = 0;
        } else {
            for (;;) {
                ssize_t r = read(pfd, buf, SELF_UPDATE_CHUNK);
                if (r < 0 && errno == EINTR) continue;
                if (r == 0) break;
                if (r < 0 || upd_send_all(fd, buf, (size_t)r, 15000, 1) != 0) {
                    ok = 0;
                    break;
                }
            }
            free(buf);
        }
    }
    close(pfd);
    if (!ok) {
        close(fd);
        return -1;
    }
    /* Keep the socket open. A section-bounded loader hands it to the helper. */
    return fd;
}

static int upd_wait_loader_banner(int fd, char *err, size_t err_cap)
{
    char line[64];
    int rc = upd_recv_line(fd, line, sizeof line, SELF_UPDATE_LOADER_WAIT_MS, 1);
    if (rc == -2) {
        snprintf(err, err_cap, "Cancelled");
        return -2;
    }
    if (rc == 0 && strcmp(line, SELF_UPDATE_LOADER_BANNER) == 0) return 0;
    return -1;
}

static int upd_rendezvous_channel(int loader_fd, char *err, size_t err_cap)
{
    int lfd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (lfd < 0) {
        snprintf(err, err_cap, "Could not open local update socket");
        return -1;
    }
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
#ifdef __FreeBSD__
    addr.sin_len = sizeof addr;
#endif
    addr.sin_family = AF_INET;
    addr.sin_port = htons(0);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t alen = sizeof addr;
    if (bind(lfd, (struct sockaddr *)&addr, sizeof addr) != 0 ||
        getsockname(lfd, (struct sockaddr *)&addr, &alen) != 0 ||
        listen(lfd, 1) != 0) {
        close(lfd);
        snprintf(err, err_cap, "Could not listen for update helper");
        return -1;
    }
    uint16_t port = ntohs(addr.sin_port);
    char nonce[33];
    if (!upd_make_nonce(nonce) || !upd_write_rendezvous(port, nonce)) {
        close(lfd);
        snprintf(err, err_cap, "Could not prepare update helper handshake");
        return -1;
    }
    /* Loaders that read until EOF start the helper only after this half-close. */
    (void)shutdown(loader_fd, SHUT_WR);

    int64_t deadline = upd_now_ms() + 15000;
    int cfd = -1;
    while (upd_now_ms() < deadline) {
        int prc = upd_poll_fd(lfd, POLLIN, (int)(deadline - upd_now_ms()), 1);
        if (prc == -2) {
            unlink(SELF_UPDATE_RENDEZVOUS_PATH);
            close(lfd);
            snprintf(err, err_cap, "Cancelled");
            return -2;
        }
        if (prc != 0) break;
        cfd = accept(lfd, NULL, NULL);
        if (cfd < 0) continue;
        int flags = fcntl(cfd, F_GETFL, 0);
        if (flags >= 0) (void)fcntl(cfd, F_SETFL, flags | O_NONBLOCK);
        char line[96];
        char want[96];
        snprintf(want, sizeof want, "HELLO %s", nonce);
        if (upd_recv_line(cfd, line, sizeof line, 5000, 1) == 0 && strcmp(line, want) == 0) {
            break;
        }
        close(cfd);
        cfd = -1;
    }
    unlink(SELF_UPDATE_RENDEZVOUS_PATH);
    close(lfd);
    if (cfd < 0) {
        snprintf(err, err_cap, "The update helper did not connect back");
        return -1;
    }
    return cfd;
}

static int upd_open_helper_channel(int *out_fd, char *err, size_t err_cap)
{
    *out_fd = -1;
    unlink(SELF_UPDATE_RENDEZVOUS_PATH);
    int loader_fd = upd_send_helper_to_loader();
    if (loader_fd < 0) {
        snprintf(err, err_cap, "No ELF loader answered on port %d", SELF_UPDATE_LOADER_PORT);
        return -1;
    }

    int banner = upd_wait_loader_banner(loader_fd, err, err_cap);
    if (banner == -2) {
        close(loader_fd);
        return -2;
    }
    if (banner == 0) {
        *out_fd = loader_fd;
        return 0;
    }

    int cfd = upd_rendezvous_channel(loader_fd, err, err_cap);
    close(loader_fd);
    if (cfd < 0) return strcmp(err, "Cancelled") == 0 ? -2 : -1;
    *out_fd = cfd;
    return 0;
}

typedef struct {
    int fd;
    EVP_MD_CTX *md;
    uint64_t sent;
    uint64_t limit;
    int failed;
} upd_stream_t;

static int upd_stream_chunk(upd_stream_t *st, const void *data, size_t len)
{
    if (len == 0) return 0;
    if (upd_is_cancelled()) {
        st->failed = -2;
        return -2;
    }
    if (len > SELF_UPDATE_PIECE || len > st->limit - st->sent) {
        st->failed = -1;
        return -1;
    }
    uint8_t hdr[4] = {
        (uint8_t)(len & 0xffu),
        (uint8_t)((len >> 8) & 0xffu),
        (uint8_t)((len >> 16) & 0xffu),
        (uint8_t)((len >> 24) & 0xffu)
    };
    if (upd_send_all(st->fd, hdr, 4, 60000, 1) != 0 ||
        upd_send_all(st->fd, data, len, 60000, 1) != 0) {
        st->failed = upd_is_cancelled() ? -2 : -1;
        return st->failed;
    }
    if (EVP_DigestUpdate(st->md, data, len) != 1) {
        st->failed = -1;
        return -1;
    }
    st->sent += len;
    upd_set_state("downloading", st->sent, st->limit, NULL);
    return 0;
}

#ifndef SELF_UPDATE_HOST_TEST
static int upd_avio_interrupt(void *opaque)
{
    (void)opaque;
    return upd_is_cancelled();
}

static int upd_download_to_helper(const char *url, upd_stream_t *st, char *err, size_t err_cap)
{
    AVDictionary *opts = NULL;
    av_dict_set(&opts, "protocol_whitelist", "https,tls,tcp", 0);
    av_dict_set(&opts, "timeout", "15000000", 0);
    av_dict_set(&opts, "rw_timeout", "30000000", 0);
    av_dict_set(&opts, "seekable", "0", 0);
    av_dict_set(&opts, "reconnect", "0", 0);
    av_dict_set(&opts, "user_agent", "Nuvio-Pro-PS5-Updater", 0);
#if SELF_UPDATE_PR_CHANNEL
    char token[256];
    char headers[384];
    if (!upd_read_token(token, sizeof token)) {
        snprintf(err, err_cap, "PR update token missing");
        return -1;
    }
    snprintf(headers, sizeof headers,
             "Authorization: Bearer %s\r\nAccept: application/octet-stream\r\n"
             "X-GitHub-Api-Version: 2022-11-28\r\n", token);
    memset(token, 0, sizeof token);
    av_dict_set(&opts, "headers", headers, 0);
#endif
    AVIOInterruptCB icb = {upd_avio_interrupt, NULL};
    AVIOContext *io = NULL;
    int rc = avio_open2(&io, url, AVIO_FLAG_READ, &icb, &opts);
    av_dict_free(&opts);
    if (rc < 0) {
        if (upd_is_cancelled()) {
            snprintf(err, err_cap, "Cancelled");
            return -2;
        }
        snprintf(err, err_cap, "Could not download release package");
        return -1;
    }
    uint8_t *buf = (uint8_t *)malloc(SELF_UPDATE_CHUNK);
    if (!buf) {
        avio_closep(&io);
        snprintf(err, err_cap, "Out of memory during download");
        return -1;
    }
    int ok = 0;
    for (;;) {
        int n = avio_read(io, buf, (int)SELF_UPDATE_CHUNK);
        if (n == AVERROR_EOF || n == 0) break;
        if (n < 0) {
            ok = upd_is_cancelled() ? -2 : -1;
            snprintf(err, err_cap, ok == -2 ? "Cancelled" : "Download interrupted");
            break;
        }
        int crc = upd_stream_chunk(st, buf, (size_t)n);
        if (crc != 0) {
            ok = crc;
            snprintf(err, err_cap, crc == -2 ? "Cancelled" : "Could not send download to helper");
            break;
        }
    }
    free(buf);
    avio_closep(&io);
    return ok;
}
#else
static int upd_host_download_to_helper(const char *url, upd_stream_t *st, char *err, size_t err_cap);
#define upd_download_to_helper upd_host_download_to_helper
#endif

static int upd_digest_matches(const uint8_t digest[32], const char *want_hex)
{
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; ++i) {
        if (tolower((unsigned char)want_hex[i * 2]) != hex[digest[i] >> 4] ||
            tolower((unsigned char)want_hex[i * 2 + 1]) != hex[digest[i] & 15])
            return 0;
    }
    return 1;
}

static void *upd_worker(void *arg)
{
    (void)arg;
    upd_job_req_t req;
    pthread_mutex_lock(&s_upd_mx);
    req = s_upd_req;
    pthread_mutex_unlock(&s_upd_mx);

    char err[192] = {0};
    int fd = -1;
    EVP_MD_CTX *md = NULL;
    upd_set_state("starting", 0, req.size, NULL);

    int orc = upd_open_helper_channel(&fd, err, sizeof err);
    if (orc != 0) {
        upd_set_state(orc == -2 ? "cancelled" : "failed", 0, req.size, orc == -2 ? NULL : err);
        goto finish;
    }

    char header[1024];
    const char *avail = req.content_version[0] ? req.content_version : "*";
    int hn = snprintf(header, sizeof header,
                      "%s\nupdate\n%s\n%s\n%s\n%llu\n%s\n%s\n%s\n",
                      SELF_UPDATE_MAGIC, SELF_UPDATE_TITLE_ID, req.installed_version,
                      avail, (unsigned long long)req.size, req.sha256,
                      SELF_UPDATE_APP_NAME, req.version);
    if (hn <= 0 || (size_t)hn >= sizeof header ||
        upd_send_all(fd, header, (size_t)hn, 15000, 1) != 0) {
        upd_set_state(upd_is_cancelled() ? "cancelled" : "failed", 0, req.size,
                      upd_is_cancelled() ? NULL : "Could not send request to update helper");
        goto finish;
    }

    char line[SELF_UPDATE_LINE + 2];
    int rrc = upd_recv_line(fd, line, sizeof line, 30000, 1);
    if (rrc != 0) {
        upd_set_state(rrc == -2 ? "cancelled" : "failed", 0, req.size,
                      rrc == -2 ? NULL : "Update helper did not respond");
        goto finish;
    }
    if (strncmp(line, "fail ", 5) == 0) {
        upd_set_state("failed", 0, req.size, line + 5);
        goto finish;
    }
    if (strcmp(line, "ready") != 0) {
        upd_set_state("failed", 0, req.size, "Unexpected response from update helper");
        goto finish;
    }

    md = EVP_MD_CTX_new();
    if (!md || EVP_DigestInit_ex(md, EVP_sha256(), NULL) != 1) {
        upd_set_state("failed", 0, req.size, "Could not initialize SHA-256");
        goto finish;
    }

    upd_set_state("downloading", 0, req.size, NULL);
    upd_stream_t stream = {fd, md, 0, req.size, 0};
    int drc = upd_download_to_helper(req.url, &stream, err, sizeof err);
    if (drc != 0) {
        upd_set_state(drc == -2 ? "cancelled" : "failed", stream.sent, req.size,
                      drc == -2 ? NULL : err);
        goto finish;
    }
    uint8_t zero[4] = {0, 0, 0, 0};
    if (upd_send_all(fd, zero, 4, 30000, 1) != 0) {
        upd_set_state(upd_is_cancelled() ? "cancelled" : "failed", stream.sent, req.size,
                      upd_is_cancelled() ? NULL : "Could not finish transfer to helper");
        goto finish;
    }

    uint8_t digest[32];
    unsigned int dlen = 0;
    if (stream.sent != req.size ||
        EVP_DigestFinal_ex(md, digest, &dlen) != 1 ||
        !upd_digest_matches(digest, req.sha256)) {
        upd_set_state("failed", stream.sent, req.size,
                      "Downloaded file did not match release checksum");
        goto finish;
    }

    upd_set_state("unpacking", 0, 0, NULL);
    for (;;) {
        int lrc = upd_recv_line(fd, line, sizeof line, 60000, 1);
        if (lrc == -2) {
            (void)upd_send_all(fd, "cancel\n", 7, 2000, 0);
            upd_set_state("cancelled", 0, 0, NULL);
            goto finish;
        }
        if (lrc != 0) {
            upd_set_state("failed", 0, 0, "Lost connection to update helper while unpacking");
            goto finish;
        }
        if (strncmp(line, "p ", 2) == 0) {
            unsigned long long u_done = 0, u_total = 0;
            if (sscanf(line + 2, "%llu %llu", &u_done, &u_total) == 2)
                upd_set_state("unpacking", (uint64_t)u_done, (uint64_t)u_total, NULL);
            continue;
        }
        if (strncmp(line, "fail ", 5) == 0) {
            upd_set_state("failed", 0, 0, line + 5);
            goto finish;
        }
        if (strcmp(line, "staged") == 0) {
            break;
        }
    }

    upd_set_state("ready", 1, 1, NULL);
    for (;;) {
        pthread_mutex_lock(&s_upd_mx);
        int do_cancel = s_upd_cancel;
        int do_apply = s_upd_apply_req;
        pthread_mutex_unlock(&s_upd_mx);
        if (do_cancel) {
            (void)upd_send_all(fd, "cancel\n", 7, 2000, 0);
            upd_set_state("cancelled", 0, 0, NULL);
            goto finish;
        }
        if (do_apply) break;
        struct timespec ts = {0, 50000000L};
        nanosleep(&ts, NULL);
    }

    if (upd_send_all(fd, "apply\n", 6, 5000, 0) != 0 ||
        upd_recv_line(fd, line, sizeof line, 10000, 0) != 0 ||
        strcmp(line, "applying") != 0) {
        upd_set_state("failed", 0, 0, "Update helper refused to apply staged files");
        goto finish;
    }

    pthread_mutex_lock(&s_upd_mx);
    s_upd_phase = "applying";
    s_upd_exit_requested = 1;
    pthread_mutex_unlock(&s_upd_mx);

finish:
    if (md) EVP_MD_CTX_free(md);
    if (fd >= 0) close(fd);
    pthread_mutex_lock(&s_upd_mx);
    s_upd_active = 0;
    pthread_mutex_unlock(&s_upd_mx);
    return NULL;
}

static void upd_escape_json(const char *src, char *out, size_t cap)
{
    size_t n = 0;
    for (size_t i = 0; src && src[i] && n + 2 < cap; ++i) {
        unsigned char c = (unsigned char)src[i];
        if (c == '"' || c == '\\') {
            if (n + 3 >= cap) break;
            out[n++] = '\\';
            out[n++] = (char)c;
        } else if (c >= 0x20 && c < 0x7f) {
            out[n++] = (char)c;
        }
    }
    out[n] = '\0';
}

static int upd_build_status_json(char *out, size_t cap)
{
    pthread_mutex_lock(&s_upd_mx);
    const char *phase = s_upd_phase;
    uint64_t done = s_upd_done;
    uint64_t total = s_upd_total;
    char err_copy[192];
    snprintf(err_copy, sizeof err_copy, "%s", s_upd_error);
    pthread_mutex_unlock(&s_upd_mx);

    char esc[384];
    upd_escape_json(err_copy, esc, sizeof esc);
    int pct = -1;
    if (total > 0) {
        uint64_t clamped = done > total ? total : done;
        pct = (int)((clamped * 100u) / total);
    }
    if (pct >= 0) {
        return snprintf(out, cap,
                        "{\"phase\":\"%s\",\"done\":%llu,\"total\":%llu,\"percent\":%d,\"error\":\"%s\"}",
                        phase, (unsigned long long)done, (unsigned long long)total, pct, esc);
    }
    return snprintf(out, cap,
                    "{\"phase\":\"%s\",\"done\":%llu,\"total\":%llu,\"percent\":null,\"error\":\"%s\"}",
                    phase, (unsigned long long)done, (unsigned long long)total, esc);
}

static int upd_start_request(const char *body, size_t body_len, char *err, size_t err_cap)
{
    cJSON *root = body && body_len ? cJSON_ParseWithLength(body, body_len) : NULL;
    if (!root || !cJSON_IsObject(root)) {
        cJSON_Delete(root);
        snprintf(err, err_cap, "Invalid update request");
        return 400;
    }
    const cJSON *url = cJSON_GetObjectItemCaseSensitive(root, "url");
    const cJSON *sha = cJSON_GetObjectItemCaseSensitive(root, "sha256");
    const cJSON *sz = cJSON_GetObjectItemCaseSensitive(root, "size");
    const cJSON *ver = cJSON_GetObjectItemCaseSensitive(root, "version");
    const cJSON *cv = cJSON_GetObjectItemCaseSensitive(root, "contentVersion");

    upd_job_req_t req;
    memset(&req, 0, sizeof req);
    if (!cJSON_IsString(url) || !upd_valid_url(url->valuestring)) {
        cJSON_Delete(root);
        snprintf(err, err_cap, "Untrusted update package address");
        return 400;
    }
    if (!cJSON_IsString(sha) || !upd_valid_hex64(sha->valuestring)) {
        cJSON_Delete(root);
        snprintf(err, err_cap, "Release has no valid SHA-256 checksum");
        return 400;
    }
    if (!cJSON_IsNumber(sz) || sz->valuedouble < (double)SELF_UPDATE_MIN_BYTES ||
        sz->valuedouble > (double)SELF_UPDATE_MAX_ARCHIVE) {
        cJSON_Delete(root);
        snprintf(err, err_cap, "Release package size is out of bounds");
        return 400;
    }
    int ver_valid = cJSON_IsString(ver) && ver->valuestring[0] &&
                    strlen(ver->valuestring) < sizeof req.version;
    for (size_t i = 0; ver_valid && ver->valuestring[i]; ++i) {
        unsigned char c = (unsigned char)ver->valuestring[i];
        if (c < 0x20 || c >= 0x7f) ver_valid = 0;
    }
    if (!ver_valid) {
        cJSON_Delete(root);
        snprintf(err, err_cap, "Release version label is invalid");
        return 400;
    }
    if (cJSON_IsString(cv) && cv->valuestring[0]) {
        if (!upd_valid_content_version(cv->valuestring)) {
            cJSON_Delete(root);
            snprintf(err, err_cap, "Invalid contentVersion");
            return 400;
        }
        snprintf(req.content_version, sizeof req.content_version, "%s", cv->valuestring);
    }
    snprintf(req.url, sizeof req.url, "%s", url->valuestring);
    snprintf(req.sha256, sizeof req.sha256, "%s", sha->valuestring);
    snprintf(req.version, sizeof req.version, "%s", ver->valuestring);
    req.size = (uint64_t)sz->valuedouble;
    cJSON_Delete(root);

    if (!upd_helper_present() || !upd_read_installed_version(req.installed_version)) {
        snprintf(err, err_cap, "In-app self-update is not available in this build");
        return 409;
    }

    pthread_mutex_lock(&s_upd_mx);
    if (s_upd_blocked) {
        pthread_mutex_unlock(&s_upd_mx);
        snprintf(err, err_cap, "Stop playback before installing an update");
        return 409;
    }
    if (s_upd_active) {
        pthread_mutex_unlock(&s_upd_mx);
        snprintf(err, err_cap, "An update is already in progress");
        return 409;
    }
    s_upd_req = req;
    s_upd_active = 1;
    s_upd_cancel = 0;
    s_upd_apply_req = 0;
    s_upd_exit_requested = 0;
    s_upd_phase = "starting";
    s_upd_done = 0;
    s_upd_total = req.size;
    s_upd_error[0] = '\0';
    pthread_mutex_unlock(&s_upd_mx);

    pthread_t th;
    if (pthread_create(&th, NULL, upd_worker, NULL) != 0) {
        pthread_mutex_lock(&s_upd_mx);
        s_upd_active = 0;
        s_upd_phase = "failed";
        snprintf(s_upd_error, sizeof s_upd_error, "Could not start update worker");
        pthread_mutex_unlock(&s_upd_mx);
        snprintf(err, err_cap, "Could not start update worker");
        return 500;
    }
    pthread_detach(th);
    return 200;
}

#ifndef SELF_UPDATE_HOST_TEST
static void serve_self_update(int fd, const char *method, const char *path,
                              char *req, size_t got, size_t hl)
{
    if (strcmp(path, "/evo/update/pr-releases") == 0) {
        if (strcmp(method, "GET") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
#if !SELF_UPDATE_PR_CHANNEL
        respond(fd, "404 Not Found", "application/json", "{}", 2);
        return;
#else
        char token[256];
        if (!upd_read_token(token, sizeof token)) {
            respond(fd, "503 Service Unavailable", "application/json",
                    "{\"error\":\"PR update token missing\"}", 35);
            return;
        }
        char auth[320];
        snprintf(auth, sizeof auth, "Authorization: Bearer %s", token);
        memset(token, 0, sizeof token);
        const char *headers[] = {
            auth,
            "Accept: application/vnd.github+json",
            "X-GitHub-Api-Version: 2022-11-28",
            "User-Agent: Nuvio-Pro-PS5-Updater"
        };
        char *body = NULL;
        size_t length = 0;
        int status = 0;
        int rc = evo_net_http_get_sync(SELF_UPDATE_RELEASES_URL, headers, 4, &body, &length, &status);
        memset(auth, 0, sizeof auth);
        if (rc != 0 || !body || status != 200 || length == 0 || length > 8 * 1024 * 1024) {
            free(body);
            respond(fd, "502 Bad Gateway", "application/json",
                    "{\"error\":\"Could not list PR releases\"}", 38);
            return;
        }
        respond(fd, "200 OK", "application/json", body, length);
        free(body);
        return;
#endif
    }
    if (strcmp(path, "/evo/update/capabilities") == 0) {
        if (strcmp(method, "GET") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
        char ver[16] = {0};
        int supported = upd_helper_present() && upd_read_installed_version(ver);
        char out[256];
        int n = snprintf(out, sizeof out,
                         "{\"supported\":%s,\"installedContentVersion\":\"%s\",\"titleId\":\"%s\"}",
                         supported ? "true" : "false", ver, SELF_UPDATE_TITLE_ID);
        respond(fd, "200 OK", "application/json", out, (size_t)n);
        return;
    }
    if (strcmp(path, "/evo/update/status") == 0) {
        if (strcmp(method, "GET") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
        char out[640];
        int n = upd_build_status_json(out, sizeof out);
        respond(fd, "200 OK", "application/json", out, (size_t)n);
        return;
    }
    if (strcmp(path, "/evo/update/start") == 0) {
        if (strcmp(method, "POST") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
        char length[32];
        long size = header_value(req, hl, "Content-Length", length, sizeof length) ? parse_long(length) : -1;
        if (size < 2 || size > 4096) {
            respond(fd, "400 Bad Request", "application/json",
                    "{\"ok\":false,\"error\":\"Invalid update request size\"}", 52);
            return;
        }
        char body[4097];
        size_t have = got > hl ? got - hl : 0;
        if (have > (size_t)size) have = (size_t)size;
        if (have) memcpy(body, req + hl, have);
        while (have < (size_t)size) {
            ssize_t r = recv(fd, body + have, (size_t)size - have, 0);
            if (r <= 0) break;
            have += (size_t)r;
        }
        body[have] = '\0';
        char err[192] = {0};
        int status = have == (size_t)size ? upd_start_request(body, have, err, sizeof err) : 400;
        if (status == 200) {
            char out[640];
            int n = upd_build_status_json(out, sizeof out);
            respond(fd, "200 OK", "application/json", out, (size_t)n);
        } else {
            char esc[384], out[512];
            upd_escape_json(err[0] ? err : "Incomplete update request", esc, sizeof esc);
            int n = snprintf(out, sizeof out, "{\"ok\":false,\"error\":\"%s\"}", esc);
            respond(fd, status == 409 ? "409 Conflict" :
                        status == 400 ? "400 Bad Request" : "500 Internal Server Error",
                    "application/json", out, (size_t)n);
        }
        return;
    }
    if (strcmp(path, "/evo/update/cancel") == 0) {
        if (strcmp(method, "POST") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
        pthread_mutex_lock(&s_upd_mx);
        if (s_upd_active && strcmp(s_upd_phase, "applying") != 0) s_upd_cancel = 1;
        pthread_mutex_unlock(&s_upd_mx);
        char out[640];
        int n = upd_build_status_json(out, sizeof out);
        respond(fd, "200 OK", "application/json", out, (size_t)n);
        return;
    }
    if (strcmp(path, "/evo/update/apply") == 0) {
        if (strcmp(method, "POST") != 0) {
            respond(fd, "405 Method Not Allowed", "application/json", "{}", 2);
            return;
        }
        pthread_mutex_lock(&s_upd_mx);
        int ok = s_upd_active && strcmp(s_upd_phase, "ready") == 0;
        if (ok) s_upd_apply_req = 1;
        pthread_mutex_unlock(&s_upd_mx);
        if (ok) {
            respond(fd, "200 OK", "application/json", "{\"ok\":true,\"phase\":\"applying\"}", 31);
        } else {
            respond(fd, "409 Conflict", "application/json",
                    "{\"ok\":false,\"error\":\"Update is not staged and ready to apply\"}", 64);
        }
        return;
    }
    respond(fd, "404 Not Found", "application/json", "{}", 2);
}

void evo_webui_update_set_blocked(int blocked)
{
    pthread_mutex_lock(&s_upd_mx);
    s_upd_blocked = blocked ? 1 : 0;
    if (blocked && s_upd_active && strcmp(s_upd_phase, "applying") != 0) s_upd_cancel = 1;
    pthread_mutex_unlock(&s_upd_mx);
}

int evo_webui_take_update_exit(void)
{
    pthread_mutex_lock(&s_upd_mx);
    int take = s_upd_exit_requested;
    s_upd_exit_requested = 0;
    pthread_mutex_unlock(&s_upd_mx);
    return take;
}
#endif
