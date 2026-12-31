"""Host tests for the PS5 self-updater helper (PSU1, zlib ZIP verification, atomic swap)."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile

from tests.test_native_subtitles import source_file

ROOT = Path(__file__).resolve().parents[1]

HARNESS_C = r'''
#define SELF_UPDATE_LIBRARY
#include "self_updater.c"

static long sock_read(void *user, void *data, size_t size) {
    int fd = (int)(intptr_t)user;
    for (;;) {
        ssize_t n = read(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        return (long)n;
    }
}
static long sock_write(void *user, const void *data, size_t size) {
    int fd = (int)(intptr_t)user;
    for (;;) {
        ssize_t n = write(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        return (long)n;
    }
}
static int mock_space(void *user, const char *path, uint64_t *bytes) {
    (void)path;
    *bytes = *(uint64_t *)user;
    return 1;
}
static void mock_notify(void *user, const char *msg) {
    const char *path = (const char *)user;
    FILE *f = fopen(path, "w");
    if (f) { fputs(msg, f); fclose(f); }
}

int main(int argc, char **argv) {
    if (argc < 9) return 2;
    unsigned port = (unsigned)atoi(argv[1]);
    const char *root1 = argv[2];
    const char *root2 = argv[3];
    const char *drive = argv[4];
    const char *reg = argv[5];
    const char *sandboxes = argv[6];
    const char *receipts = argv[7];
    const char *notify_file = argv[8];
    uint64_t free_bytes = argc > 9 ? strtoull(argv[9], NULL, 10) : (2ull << 30);

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return 3;
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr) != 0) {
        close(fd);
        return 4;
    }

    const char *roots[3] = { root1, root2[0] ? root2 : NULL, NULL };
    const char *drives[2] = { drive, NULL };
    self_update_env_t env = {0};
    env.roots = roots;
    env.drives = drives;
    env.registered = reg[0] ? reg : NULL;
    env.sandboxes = sandboxes;
    env.store_receipts = receipts[0] ? receipts : NULL;
    env.exit_wait_ms = 3000u;
    env.settle_ms = 50u;
    env.space = mock_space;
    env.notify = mock_notify;
    env.user = (void *)notify_file;
    /* Pass free_bytes via static since env.user holds notify_file. */
    static uint64_t s_free;
    s_free = free_bytes;
    (void)s_free;
    env.space = NULL;
    if (argc > 9) {
        /* Custom space test: use negative/low free_bytes via separate callback below. */
        env.user = &s_free;
        env.space = mock_space;
        env.notify = NULL;
    }

    self_update_io_t io = { sock_read, sock_write, (void *)(intptr_t)fd };
    int rc = self_update_run(&env, &io);
    shutdown(fd, SHUT_RDWR);
    close(fd);
    return rc;
}
'''


def make_param(title='PPSA99996', content_version='01.000.015'):
    return json.dumps({
        'titleId': title,
        'contentId': f'UP9000-{title}_00-NUVIOPS500000000',
        'contentVersion': content_version,
        'localizedParameters': {'en-US': {'titleName': 'Nuvio Pro'}},
    }, indent=2) + '\n'


def build_zip(path, entries, compression=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, 'w', compression=compression) as z:
        for name, data in entries:
            if isinstance(data, tuple):
                # (content, external_attr)
                zi = zipfile.ZipInfo(name)
                zi.create_system = 3
                zi.external_attr = data[1]
                z.writestr(zi, data[0])
            else:
                z.writestr(name, data)


class SelfUpdateHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.bin = Path(cls.tmp.name) / 'self_updater_test'
        harness = Path(cls.tmp.name) / 'harness.c'
        harness.write_text(HARNESS_C)
        # The orb's target Clang lacks host ASan runtimes; GCC ships them.
        compiler = shutil.which('gcc') or shutil.which('clang') or shutil.which('cc')
        sanitizers = ['-fsanitize=address,undefined', '-fno-omit-frame-pointer'] if compiler and Path(compiler).name.startswith('gcc') else []
        cmd = [
            compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
            *sanitizers,
            '-I', str(ROOT / 'scripts'),
            str(harness), str(ROOT / 'vendor/sha256.c'),
            '-lz', '-lpthread', '-o', str(cls.bin),
        ]
        subprocess.run(cmd, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run_session(self, drive, root1, root2, reg, sandboxes, receipts,
                     header_lines, archive_bytes, *, action='apply',
                     close_sandbox_after_applying=None, free_bytes=None):
        notify_file = drive / 'notify.txt'
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        args = [str(self.bin), str(port), str(root1), str(root2 or ''),
                str(drive), str(reg or ''), str(sandboxes), str(receipts or ''),
                str(notify_file)]
        if free_bytes is not None:
            args.append(str(free_bytes))
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lines = []
        try:
            srv.settimeout(5)
            conn, _ = srv.accept()
            conn.settimeout(10)
            f = conn.makefile('rwb', buffering=0)
            f.write(('\n'.join(header_lines) + '\n').encode())

            def read_line():
                raw = f.readline()
                return raw.decode('utf-8', 'replace').rstrip('\n') if raw else None

            first = read_line()
            lines.append(first)
            if first == 'ready':
                # Stream archive in 8 KiB chunks followed by 0-length end marker.
                for off in range(0, len(archive_bytes), 8192):
                    chunk = archive_bytes[off:off + 8192]
                    f.write(struct.pack('<I', len(chunk)) + chunk)
                f.write(struct.pack('<I', 0))
                while True:
                    line = read_line()
                    if line is None:
                        break
                    lines.append(line)
                    if line == 'staged' or line.startswith('fail '):
                        break
                if lines[-1] == 'staged':
                    if action == 'apply':
                        f.write(b'apply\n')
                        ack = read_line()
                        lines.append(ack)
                        if ack == 'applying' and close_sandbox_after_applying:
                            close_sandbox_after_applying()
                    elif action == 'cancel':
                        f.write(b'cancel\n')
            conn.close()
        finally:
            srv.close()
            out, err = proc.communicate(timeout=15)
        return proc.returncode, lines, notify_file.read_text() if notify_file.exists() else '', err.decode()

    def test_end_to_end_stage_swap_refresh_receipt_and_notify(self):
        with tempfile.TemporaryDirectory() as td:
            drive = Path(td)
            hb = drive / 'homebrew'
            installed = hb / 'PPSA99996'
            (installed / 'sce_sys').mkdir(parents=True)
            (installed / 'webui').mkdir(parents=True)
            (installed / 'eboot.bin').write_bytes(b'OLD-EBOOT')
            (installed / 'webui/index.html').write_text('old ui')
            (installed / 'user-extra.txt').write_text('keep me')
            (installed / 'sce_sys/param.json').write_text(make_param(content_version='01.000.015'))
            (installed / 'sce_sys/icon0.png').write_bytes(b'OLD-ICON')

            reg = drive / 'user'
            (reg / 'app/PPSA99996/sce_sys').mkdir(parents=True)
            (reg / 'appmeta/PPSA99996').mkdir(parents=True)
            (reg / 'app/PPSA99996/mount.lnk').write_text(str(installed) + '\n')
            (reg / 'app/PPSA99996/icon0.png').write_bytes(b'OLD-ICON')

            sandboxes = drive / 'sandbox'
            running_box = sandboxes / 'PPSA99996_000'
            running_box.mkdir(parents=True)

            receipts = drive / 'prosperostore'
            receipts.mkdir()
            receipt_path = receipts / 'PPSA99996.json'
            receipt_path.write_text(json.dumps({
                'location': str(hb),
                'contentVersion': '01.000.015',
                'releaseTag': 'v0.2.0-alpha.8',
                'sha256': '0' * 64,
                'installedAt': '2026-11-01T00:00:00Z',
            }))

            zpath = drive / 'pkg.zip'
            build_zip(zpath, [
                ('PPSA99996/eboot.bin', b'NEW-EBOOT-BYTES'),
                ('PPSA99996/webui/index.html', b'new ui 1.5.6'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
                ('PPSA99996/sce_sys/icon0.png', b'NEW-ICON'),
            ])
            raw = zpath.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()

            def simulate_exit():
                time.sleep(0.1)
                running_box.rmdir()

            rc, lines, note, stderr = self._run_session(
                drive, hb, None, reg, sandboxes, receipts,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(raw)), sha, 'Nuvio Pro', 'v0.2.0-alpha.9'],
                raw, action='apply', close_sandbox_after_applying=simulate_exit,
            )
            self.assertEqual(rc, 0, f'helper failed: lines={lines} stderr={stderr}')
            self.assertIn('ready', lines)
            self.assertIn('staged', lines)
            self.assertIn('applying', lines)
            self.assertEqual((installed / 'eboot.bin').read_bytes(), b'NEW-EBOOT-BYTES')
            self.assertEqual((installed / 'webui/index.html').read_text(), 'new ui 1.5.6')
            # Untracked local user file must stay untouched.
            self.assertEqual((installed / 'user-extra.txt').read_text(), 'keep me')
            # Mode must be 0777 so PS5 can launch without EACCES.
            self.assertEqual((installed / 'eboot.bin').stat().st_mode & 0o777, 0o777)
            # ShadowMountPlus copies refreshed.
            self.assertEqual((reg / 'app/PPSA99996/icon0.png').read_bytes(), b'NEW-ICON')
            self.assertIn('01.000.016', (reg / 'appmeta/PPSA99996/param.json').read_text())
            # ProsperoStore receipt kept in sync.
            rec = json.loads(receipt_path.read_text())
            self.assertEqual(rec['contentVersion'], '01.000.016')
            self.assertEqual(rec['releaseTag'], 'v0.2.0-alpha.9')
            self.assertEqual(rec['sha256'], sha)
            # Work directory cleaned up and notification posted.
            self.assertFalse((drive / 'self-update').exists())
            self.assertIn('Nuvio Pro was updated to v0.2.0-alpha.9', note)

    def test_security_and_cancel_controls(self):
        with tempfile.TemporaryDirectory() as td:
            drive = Path(td)
            hb = drive / 'homebrew'
            installed = hb / 'PPSA99996'
            (installed / 'sce_sys').mkdir(parents=True)
            (installed / 'eboot.bin').write_bytes(b'ORIGINAL')
            (installed / 'sce_sys/param.json').write_text(make_param(content_version='01.000.015'))
            sandboxes = drive / 'sandbox'
            sandboxes.mkdir()

            # 1. Checksum mismatch rejected and original untouched.
            zpath = drive / 'good.zip'
            build_zip(zpath, [
                ('PPSA99996/eboot.bin', b'NEW'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
            ])
            raw = zpath.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            rc, lines, _, _ = self._run_session(
                drive, hb, None, None, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(raw)), 'f' * 64, 'Nuvio Pro', 'v0.2.0-alpha.9'],
                raw,
            )
            self.assertNotEqual(rc, 0)
            self.assertTrue(any('checksum' in (l or '').lower() for l in lines), lines)
            self.assertEqual((installed / 'eboot.bin').read_bytes(), b'ORIGINAL')

            # 2. Path traversal entry rejected.
            trav = drive / 'trav.zip'
            build_zip(trav, [
                ('PPSA99996/../evil.txt', b'bad'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
            ])
            traw = trav.read_bytes()
            rc, lines, _, _ = self._run_session(
                drive, hb, None, None, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(traw)), hashlib.sha256(traw).hexdigest(), 'Nuvio Pro', 'v0.2.0-alpha.9'],
                traw,
            )
            self.assertNotEqual(rc, 0)
            self.assertTrue(any('unexpected path' in (l or '').lower() for l in lines), lines)

            # 3. Symlink entry rejected.
            sym = drive / 'sym.zip'
            build_zip(sym, [
                ('PPSA99996/link', (b'/etc/passwd', (0o120777 << 16))),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
            ])
            sraw = sym.read_bytes()
            rc, lines, _, _ = self._run_session(
                drive, hb, None, None, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(sraw)), hashlib.sha256(sraw).hexdigest(), 'Nuvio Pro', 'v0.2.0-alpha.9'],
                sraw,
            )
            self.assertNotEqual(rc, 0)
            self.assertTrue(any('symlink' in (l or '').lower() for l in lines), lines)

            # 4. Same or older contentVersion in staged param.json rejected.
            older = drive / 'older.zip'
            build_zip(older, [
                ('PPSA99996/eboot.bin', b'OLD'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.015').encode()),
            ])
            oraw = older.read_bytes()
            rc, lines, _, _ = self._run_session(
                drive, hb, None, None, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(oraw)), hashlib.sha256(oraw).hexdigest(), 'Nuvio Pro', 'v0.2.0-alpha.9'],
                oraw,
            )
            self.assertNotEqual(rc, 0)
            self.assertTrue(any('not newer' in (l or '').lower() for l in lines), lines)

            # 5. Cancel after staged cleans up and leaves original intact.
            rc, lines, _, _ = self._run_session(
                drive, hb, None, None, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(raw)), sha, 'Nuvio Pro', 'v0.2.0-alpha.9'],
                raw, action='cancel',
            )
            self.assertNotEqual(rc, 0)
            self.assertIn('staged', lines)
            self.assertEqual((installed / 'eboot.bin').read_bytes(), b'ORIGINAL')
            self.assertFalse((drive / 'self-update').exists())

            # 6. ShadowMountPlus image install (mount_img.lnk) is refused cleanly.
            reg = drive / 'user_img'
            (reg / 'app/PPSA99996').mkdir(parents=True)
            (reg / 'app/PPSA99996/mount_img.lnk').write_text('/data/homebrew/PPSA99996.ffpfsc')
            rc, lines, _, _ = self._run_session(
                drive, hb, None, reg, sandboxes, None,
                ['PSU1', 'update', 'PPSA99996', '01.000.015', '*',
                 str(len(raw)), sha, 'Nuvio Pro', 'v0.2.0-alpha.9'],
                raw,
            )
            self.assertNotEqual(rc, 0)
            self.assertTrue(any('image' in (l or '').lower() for l in lines), lines)

    def test_in_app_worker_url_validation_and_rendezvous_eof_loader(self):
        """Verify ps5-self-update.c rejects untrusted URLs and completes a full
        EOF-reading loader rendezvous + PSU1 stream with the real self_updater.c."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            helper_bin = root / 'fake-self-updater.elf'
            helper_bin.write_bytes(b'\x7fELF' + b'X' * 256)
            param_path = root / 'param.json'
            param_path.write_text(make_param(content_version='01.000.015'))
            rend_path = root / 'self-update.rendezvous'

            # Installed title folder + archive
            hb = root / 'homebrew'
            installed = hb / 'PPSA99996'
            (installed / 'sce_sys').mkdir(parents=True)
            (installed / 'eboot.bin').write_bytes(b'OLD-EBOOT')
            (installed / 'sce_sys/param.json').write_text(make_param(content_version='01.000.015'))
            sandboxes = root / 'sandbox'
            sandboxes.mkdir()

            zpath = root / 'PPSA99996.zip'
            build_zip(zpath, [
                ('PPSA99996/eboot.bin', b'NEW-EBOOT-VIA-RENDEZVOUS'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
            ])
            raw = zpath.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()

            # Mock pre-v0.21 EOF-reading ELF loader on localhost ephemeral port.
            loader_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            loader_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            loader_srv.bind(('127.0.0.1', 0))
            loader_srv.listen(1)
            loader_port = loader_srv.getsockname()[1]

            loader_err = []
            helper_rc = []

            def run_eof_loader():
                try:
                    loader_srv.settimeout(10)
                    c, _ = loader_srv.accept()
                    received = bytearray()
                    while True:
                        chunk = c.recv(4096)
                        if not chunk:
                            break
                        received.extend(chunk)
                    c.close()
                    if bytes(received) != helper_bin.read_bytes():
                        loader_err.append('helper ELF bytes mismatch')
                        return
                    # Emulate self-updater.elf opening rendezvous and sending HELLO <nonce>.
                    if (rend_path.stat().st_mode & 0o777) != 0o777:
                        loader_err.append('rendezvous mode is not 0777')
                        return
                    port_s, nonce = rend_path.read_text().strip().split()
                    rend_path.unlink(missing_ok=True)
                    r_sock = socket.create_connection(('127.0.0.1', int(port_s)), timeout=5)
                    r_sock.sendall(f'HELLO {nonce}\n'.encode())
                    # Run real self_updater_test logic by proxying to a fresh self_updater_test socket.
                    proxy_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    proxy_srv.bind(('127.0.0.1', 0))
                    proxy_srv.listen(1)
                    pport = proxy_srv.getsockname()[1]
                    notify = root / 'note.txt'
                    hp = subprocess.Popen([
                        str(self.bin), str(pport), str(hb), '', str(root), '',
                        str(sandboxes), '', str(notify),
                    ])
                    pconn, _ = proxy_srv.accept()
                    proxy_srv.close()

                    def pump(src, dst):
                        try:
                            while True:
                                b = src.recv(8192)
                                if not b:
                                    break
                                dst.sendall(b)
                        except OSError:
                            pass
                        finally:
                            try:
                                dst.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass

                    t1 = threading.Thread(target=pump, args=(r_sock, pconn))
                    t2 = threading.Thread(target=pump, args=(pconn, r_sock))
                    t1.start()
                    t2.start()
                    t1.join(timeout=10)
                    t2.join(timeout=10)
                    r_sock.close()
                    pconn.close()
                    helper_rc.append(hp.wait(timeout=10))
                except Exception as exc:
                    loader_err.append(str(exc))
                finally:
                    loader_srv.close()

            lt = threading.Thread(target=run_eof_loader)
            lt.start()

            # Extract pinned EVO cJSON so this test runs cleanly without build/.
            cjson_c = root / 'cJSON.c'
            cjson_h = root / 'cJSON.h'
            cjson_c.write_text(source_file('addons/src/cJSON.c'))
            cjson_h.write_text(source_file('addons/include/cJSON.h'))

            worker_c = root / 'worker_test.c'
            worker_c.write_text(f'''
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#define SELF_UPDATE_HOST_TEST
#define SELF_UPDATE_LOADER_PORT {loader_port}
#define SELF_UPDATE_HELPER_PATH "{helper_bin}"
#define SELF_UPDATE_PARAM_PATH "{param_path}"
#define SELF_UPDATE_RENDEZVOUS_PATH "{rend_path}"
#define SELF_UPDATE_LOADER_WAIT_MS 400
#define SELF_UPDATE_MIN_BYTES 16u
#include "ps5-self-update.c"

static const char *g_zip_path = "{zpath}";
static int upd_host_download_to_helper(const char *url, upd_stream_t *st, char *err, size_t err_cap) {{
    (void)url;
    FILE *f = fopen(g_zip_path, "rb");
    if (!f) {{ snprintf(err, err_cap, "no zip"); return -1; }}
    uint8_t buf[4096];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) {{
        int rc = upd_stream_chunk(st, buf, n);
        if (rc != 0) {{ fclose(f); return rc; }}
    }}
    fclose(f);
    return 0;
}}

int main(void) {{
    char err[192] = {{0}};
    /* 1. Reject untrusted URL and newline-injected version labels */
    const char *bad = "{{\\"url\\":\\"https://evil.example/PPSA99996.zip\\",\\"sha256\\":\\"{sha}\\",\\"size\\":{len(raw)},\\"version\\":\\"v0.2.0-alpha.9\\"}}";
    if (upd_start_request(bad, strlen(bad), err, sizeof err) != 400) return 10;
    const char *bad_ver = "{{\\"url\\":\\"https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/PPSA99996.zip\\",\\"sha256\\":\\"{sha}\\",\\"size\\":{len(raw)},\\"version\\":\\"v0.2.0\\\\ninjected\\"}}";
    if (upd_start_request(bad_ver, strlen(bad_ver), err, sizeof err) != 400) return 16;

    /* 2. Start valid update */
    const char *good = "{{\\"url\\":\\"https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/PPSA99996.zip\\",\\"sha256\\":\\"{sha}\\",\\"size\\":{len(raw)},\\"version\\":\\"v0.2.0-alpha.9\\"}}";
    if (upd_start_request(good, strlen(good), err, sizeof err) != 200) {{
        fprintf(stderr, "start failed: %s\\n", err);
        return 11;
    }}

    /* 3. Wait until ready */
    for (int i = 0; i < 200; ++i) {{
        pthread_mutex_lock(&s_upd_mx);
        const char *p = s_upd_phase;
        int act = s_upd_active;
        char e[192]; snprintf(e, sizeof e, "%s", s_upd_error);
        pthread_mutex_unlock(&s_upd_mx);
        if (strcmp(p, "ready") == 0) break;
        if (!act) {{ fprintf(stderr, "ended early: %s %s\\n", p, e); return 12; }}
        struct timespec ts = {{0, 25000000L}}; nanosleep(&ts, NULL);
    }}

    /* 4. Apply and verify exit_requested */
    char status_json[640];
    upd_build_status_json(status_json, sizeof status_json);
    if (!strstr(status_json, "\\"phase\\":\\"ready\\"")) return 15;
    pthread_mutex_lock(&s_upd_mx);
    if (strcmp(s_upd_phase, "ready") != 0) {{ pthread_mutex_unlock(&s_upd_mx); return 13; }}
    s_upd_apply_req = 1;
    pthread_mutex_unlock(&s_upd_mx);

    for (int i = 0; i < 200; ++i) {{
        pthread_mutex_lock(&s_upd_mx);
        int ex = s_upd_exit_requested;
        int act = s_upd_active;
        pthread_mutex_unlock(&s_upd_mx);
        if (ex && !act) return 0;
        struct timespec ts = {{0, 25000000L}}; nanosleep(&ts, NULL);
    }}
    return 14;
}}
''')
            worker_bin = root / 'worker_test'
            compiler = shutil.which('gcc') or shutil.which('clang') or shutil.which('cc')
            subprocess.run([
                compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra',
                '-I', str(ROOT / 'scripts'),
                '-I', str(root),
                str(worker_c), str(cjson_c),
                '-lcrypto', '-lpthread', '-o', str(worker_bin),
            ], check=True)
            res = subprocess.run([str(worker_bin)], capture_output=True, text=True, timeout=20)
            lt.join(timeout=15)
            self.assertEqual(res.returncode, 0, f'worker rc={res.returncode} stderr={res.stderr} loader_err={loader_err}')
            self.assertEqual(loader_err, [])
            self.assertEqual(helper_rc, [0])
            self.assertEqual((installed / 'eboot.bin').read_bytes(), b'NEW-EBOOT-VIA-RENDEZVOUS')

    def test_in_app_worker_keeps_size_bounded_loader_connection(self):
        """A section-bounded loader keeps the launch socket, as ProsperoStore does."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            helper_bin = root / 'fake-self-updater.elf'
            helper_bytes = b'\x7fELF' + b'Y' * 256
            helper_bin.write_bytes(helper_bytes)
            param_path = root / 'param.json'
            param_path.write_text(make_param(content_version='01.000.015'))
            rend_path = root / 'self-update.rendezvous'

            hb = root / 'homebrew'
            installed = hb / 'PPSA99996'
            (installed / 'sce_sys').mkdir(parents=True)
            (installed / 'eboot.bin').write_bytes(b'OLD-EBOOT')
            (installed / 'sce_sys/param.json').write_text(make_param(content_version='01.000.015'))
            sandboxes = root / 'sandbox'
            sandboxes.mkdir()

            zpath = root / 'PPSA99996.zip'
            build_zip(zpath, [
                ('PPSA99996/eboot.bin', b'NEW-EBOOT-VIA-LOADER'),
                ('PPSA99996/sce_sys/param.json', make_param(content_version='01.000.016').encode()),
            ])
            raw = zpath.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()

            loader_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            loader_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            loader_srv.bind(('127.0.0.1', 0))
            loader_srv.listen(1)
            loader_port = loader_srv.getsockname()[1]

            loader_err = []
            helper_rc = []

            def run_size_loader():
                try:
                    loader_srv.settimeout(10)
                    c, _ = loader_srv.accept()
                    received = bytearray()
                    while len(received) < len(helper_bytes):
                        chunk = c.recv(len(helper_bytes) - len(received))
                        if not chunk:
                            loader_err.append('loader connection closed before the helper ELF finished')
                            return
                        received.extend(chunk)
                    if bytes(received) != helper_bytes:
                        loader_err.append('helper ELF bytes mismatch')
                        return
                    c.settimeout(0.2)
                    try:
                        extra = c.recv(1)
                    except socket.timeout:
                        extra = None
                    if extra:
                        loader_err.append('protocol bytes arrived before the helper banner')
                        return
                    if rend_path.exists():
                        loader_err.append('rendezvous file written before the loader channel was chosen')
                        return
                    c.settimeout(10)
                    c.sendall(b'PSU1-LOADER\n')

                    proxy_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    proxy_srv.bind(('127.0.0.1', 0))
                    proxy_srv.listen(1)
                    pport = proxy_srv.getsockname()[1]
                    notify = root / 'note.txt'
                    hp = subprocess.Popen([
                        str(self.bin), str(pport), str(hb), '', str(root), '',
                        str(sandboxes), '', str(notify),
                    ])
                    pconn, _ = proxy_srv.accept()
                    proxy_srv.close()

                    def pump(src, dst):
                        try:
                            while True:
                                b = src.recv(8192)
                                if not b:
                                    break
                                dst.sendall(b)
                        except OSError:
                            pass
                        finally:
                            try:
                                dst.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass

                    t1 = threading.Thread(target=pump, args=(c, pconn))
                    t2 = threading.Thread(target=pump, args=(pconn, c))
                    t1.start()
                    t2.start()
                    t1.join(timeout=10)
                    t2.join(timeout=10)
                    c.close()
                    pconn.close()
                    helper_rc.append(hp.wait(timeout=10))
                except Exception as exc:
                    loader_err.append(str(exc))
                finally:
                    loader_srv.close()

            lt = threading.Thread(target=run_size_loader)
            lt.start()

            cjson_c = root / 'cJSON.c'
            cjson_h = root / 'cJSON.h'
            cjson_c.write_text(source_file('addons/src/cJSON.c'))
            cjson_h.write_text(source_file('addons/include/cJSON.h'))

            worker_c = root / 'worker_test.c'
            worker_c.write_text(f'''
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#define SELF_UPDATE_HOST_TEST
#define SELF_UPDATE_LOADER_PORT {loader_port}
#define SELF_UPDATE_HELPER_PATH "{helper_bin}"
#define SELF_UPDATE_PARAM_PATH "{param_path}"
#define SELF_UPDATE_RENDEZVOUS_PATH "{rend_path}"
#define SELF_UPDATE_LOADER_WAIT_MS 2000
#define SELF_UPDATE_MIN_BYTES 16u
#include "ps5-self-update.c"

static const char *g_zip_path = "{zpath}";
static int upd_host_download_to_helper(const char *url, upd_stream_t *st, char *err, size_t err_cap) {{
    (void)url;
    FILE *f = fopen(g_zip_path, "rb");
    if (!f) {{ snprintf(err, err_cap, "no zip"); return -1; }}
    uint8_t buf[4096];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) {{
        int rc = upd_stream_chunk(st, buf, n);
        if (rc != 0) {{ fclose(f); return rc; }}
    }}
    fclose(f);
    return 0;
}}

int main(void) {{
    char err[192] = {{0}};
    const char *good = "{{\\"url\\":\\"https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/PPSA99996.zip\\",\\"sha256\\":\\"{sha}\\",\\"size\\":{len(raw)},\\"version\\":\\"v0.2.0-alpha.9\\"}}";
    if (upd_start_request(good, strlen(good), err, sizeof err) != 200) {{
        fprintf(stderr, "start failed: %s\\n", err);
        return 11;
    }}
    for (int i = 0; i < 200; ++i) {{
        pthread_mutex_lock(&s_upd_mx);
        const char *p = s_upd_phase;
        int act = s_upd_active;
        char e[192]; snprintf(e, sizeof e, "%s", s_upd_error);
        pthread_mutex_unlock(&s_upd_mx);
        if (strcmp(p, "ready") == 0) break;
        if (!act) {{ fprintf(stderr, "ended early: %s %s\\n", p, e); return 12; }}
        struct timespec ts = {{0, 25000000L}}; nanosleep(&ts, NULL);
    }}
    char status_json[640];
    upd_build_status_json(status_json, sizeof status_json);
    if (!strstr(status_json, "\\"phase\\":\\"ready\\"")) return 15;
    pthread_mutex_lock(&s_upd_mx);
    if (strcmp(s_upd_phase, "ready") != 0) {{ pthread_mutex_unlock(&s_upd_mx); return 13; }}
    s_upd_apply_req = 1;
    pthread_mutex_unlock(&s_upd_mx);
    for (int i = 0; i < 200; ++i) {{
        pthread_mutex_lock(&s_upd_mx);
        int ex = s_upd_exit_requested;
        int act = s_upd_active;
        pthread_mutex_unlock(&s_upd_mx);
        if (ex && !act) return 0;
        struct timespec ts = {{0, 25000000L}}; nanosleep(&ts, NULL);
    }}
    return 14;
}}
''')
            worker_bin = root / 'worker_test'
            compiler = shutil.which('gcc') or shutil.which('clang') or shutil.which('cc')
            subprocess.run([
                compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra',
                '-I', str(ROOT / 'scripts'),
                '-I', str(root),
                str(worker_c), str(cjson_c),
                '-lcrypto', '-lpthread', '-o', str(worker_bin),
            ], check=True)
            res = subprocess.run([str(worker_bin)], capture_output=True, text=True, timeout=20)
            lt.join(timeout=15)
            self.assertEqual(res.returncode, 0, f'worker rc={res.returncode} stderr={res.stderr} loader_err={loader_err}')
            self.assertEqual(loader_err, [])
            self.assertEqual(helper_rc, [0])
            self.assertFalse(rend_path.exists())
            self.assertEqual((installed / 'eboot.bin').read_bytes(), b'NEW-EBOOT-VIA-LOADER')

    def test_helper_uses_open_loader_stdin(self):
        """The helper announces itself and keeps an open loader connection."""
        compiler = shutil.which('gcc') or shutil.which('clang') or shutil.which('cc')
        if not compiler:
            self.skipTest('C compiler unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / 'channel_probe'
            subprocess.run([
                compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                '-DSELF_UPDATE_LIBRARY', '-DSELF_UPDATE_CHANNEL_PROBE',
                '-I', str(ROOT / 'scripts'),
                str(ROOT / 'scripts/self_updater.c'), str(ROOT / 'vendor/sha256.c'),
                '-lz', '-lpthread', '-o', str(probe),
            ], check=True, timeout=30)

            parent, child = socket.socketpair()
            proc = subprocess.Popen([str(probe)], stdin=child, stdout=subprocess.PIPE)
            child.close()
            banner = proc.stdout.readline()
            proc.stdout.close()
            self.assertEqual(banner, b'PSU1-LOADER\n')
            self.assertEqual(proc.wait(timeout=5), 0)
            parent.close()

            read_end, write_end = os.pipe()
            os.close(write_end)
            closed = subprocess.run([str(probe)], stdin=read_end, capture_output=True, timeout=5)
            os.close(read_end)
            self.assertEqual(closed.stdout, b'PSU1-LOADER\n')
            self.assertEqual(closed.returncode, 2)

    def test_js_client_surfaces_post_apply_failure_and_idle_errors(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        client = (ROOT / 'scripts/ps5-self-update.js').resolve()
        script = f"""
import assert from 'node:assert/strict';
import {{ resolvePs5Installer }} from {json.dumps(client.as_uri())};

const pkg = {{
  tag: '0.2.0-alpha.9',
  ps5Package: {{ url: 'https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/PPSA99996.zip',
    sha256: 'a'.repeat(64), size: 12345 }}
}};
const mkResp = (status, data) => ({{ ok: status >= 200 && status < 300, status, json: async () => data }});

// 1. Async helper refusal after POST /evo/update/apply must reject with its error.
{{
  const statuses = [
    mkResp(200, {{ phase: 'ready', percent: 100 }}),
    mkResp(200, {{ phase: 'failed', error: 'Update helper refused to apply staged files' }})
  ];
  const fetchImpl = async (url) => {{
    if (url === '/evo/update/capabilities') return mkResp(200, {{ supported: true }});
    if (url === '/evo/update/start' || url === '/evo/update/apply') return mkResp(200, {{ ok: true }});
    if (url === '/evo/update/status') return statuses.shift();
    throw new Error('unexpected ' + url);
  }};
  const inst = await resolvePs5Installer(pkg, {{ fetchImpl, isPs5: true, pollIntervalMs: 5 }});
  await assert.rejects(() => inst.install(() => {{}}), /Update helper refused to apply staged files/);
}}

// 2. Unexpected idle status after start rejects instead of looping forever.
{{
  const fetchImpl = async (url) => {{
    if (url === '/evo/update/capabilities') return mkResp(200, {{ supported: true }});
    if (url === '/evo/update/start') return mkResp(200, {{ ok: true }});
    if (url === '/evo/update/status') return mkResp(200, {{ phase: 'idle' }});
    throw new Error('unexpected ' + url);
  }};
  const inst = await resolvePs5Installer(pkg, {{ fetchImpl, isPs5: true, pollIntervalMs: 5 }});
  await assert.rejects(() => inst.install(() => {{}}), /ended unexpectedly/);
}}

// 3. Connection drop after POST /evo/update/apply (normal app exit) resolves cleanly.
{{
  let polledAfterApply = false;
  let applied = false;
  const fetchImpl = async (url) => {{
    if (url === '/evo/update/capabilities') return mkResp(200, {{ supported: true }});
    if (url === '/evo/update/start') return mkResp(200, {{ ok: true }});
    if (url === '/evo/update/apply') {{ applied = true; return mkResp(200, {{ ok: true }}); }}
    if (url === '/evo/update/status') {{
      if (!applied) return mkResp(200, {{ phase: 'ready', percent: 100 }});
      polledAfterApply = true;
      throw new Error('ECONNRESET');
    }}
    throw new Error('unexpected ' + url);
  }};
  const inst = await resolvePs5Installer(pkg, {{ fetchImpl, isPs5: true, pollIntervalMs: 5 }});
  await inst.install(() => {{}});
  assert.equal(polledAfterApply, true);
}}
"""
        subprocess.run([node, '--input-type=module', '-e', script], check=True, timeout=15)

    def test_listener_thread_survives_socket_read_timeout(self):
        compiler = shutil.which('gcc') or shutil.which('clang') or shutil.which('cc')
        if not compiler:
            self.skipTest('C compiler unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / 'eagain_probe.c'
            probe.write_text(r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <errno.h>
#include <string.h>
#define SELF_UPDATE_LIBRARY
#include "self_updater.c"

typedef struct {
    int stage;
    const char *msg;
    size_t pos;
} fake_io_t;

static long fake_read(void *user, void *data, size_t size) {
    fake_io_t *io = (fake_io_t *)user;
    if (io->stage < 3) {
        io->stage++;
        errno = EAGAIN;
        return -1;
    }
    if (io->pos >= strlen(io->msg)) return 0;
    size_t avail = strlen(io->msg) - io->pos;
    if (avail > size) avail = size;
    memcpy(data, io->msg + io->pos, avail);
    io->pos += avail;
    return (long)avail;
}
static long fake_write(void *user, const void *data, size_t size) {
    (void)user; (void)data;
    return (long)size;
}
int main(void) {
    upd_session_t *s = (upd_session_t *)calloc(1, sizeof *s);
    assert(s);
    fake_io_t fio = {0, "apply\n", 0};
    s->io.read = fake_read;
    s->io.write = fake_write;
    s->io.user = &fio;
    pthread_mutex_init(&s->out_mx, NULL);
    atomic_init(&s->refs, 2);
    listener_thread(s);
    assert(atomic_load(&s->apply) == true);
    assert(atomic_load(&s->cancelled) == false);
    sess_unref(s);
    return 0;
}
''')
            binary = root / 'eagain_probe'
            subprocess.run([compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                            '-I', str(ROOT / 'scripts'), str(probe),
                            str(ROOT / 'vendor/sha256.c'), '-lz', '-lpthread', '-o', str(binary)],
                           check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)


class PrUpdateUrlTests(unittest.TestCase):
    def test_pr_channel_accepts_only_github_asset_urls(self):
        compiler = shutil.which('clang') or shutil.which('cc')
        if not compiler:
            self.skipTest('Host C compiler unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'cJSON.h').write_text(source_file('addons/include/cJSON.h'))
            (root / 'cJSON.c').write_text(source_file('addons/src/cJSON.c'))
            token = root / 'github.token'
            token.write_text('prtoken_abcdefghijklmnopqrstuv\n')
            source = root / 'probe.c'
            source.write_text(r'''
#define SELF_UPDATE_HOST_TEST
#define SELF_UPDATE_PR_CHANNEL 1
#define SELF_UPDATE_TOKEN_PATH "%s"
#include "ps5-self-update.c"
static int upd_host_download_to_helper(const char *url, upd_stream_t *st, char *err, size_t err_cap) {
    (void)url; (void)st; (void)err; (void)err_cap;
    return -1;
}
int main(void) {
    char token[256];
    if (!upd_valid_url("https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/99")) return 1;
    if (upd_valid_url("https://github.com/speed-y/nuvio-pro-ps5/releases/download/pr-9/PPSA99995.zip")) return 2;
    if (upd_valid_url("https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/99/extra")) return 3;
    if (upd_valid_url("https://evil.example/releases/assets/99")) return 4;
    if (!upd_read_token(token, sizeof token)) return 5;
    if (strcmp(token, "prtoken_abcdefghijklmnopqrstuv") != 0) return 6;
    return 0;
}
''' % token)
            binary = root / 'probe'
            subprocess.run([compiler, '-std=c11', '-D_DEFAULT_SOURCE', '-Wall', '-Wextra',
                            '-I', str(ROOT / 'scripts'), '-I', str(root),
                            str(source), str(root / 'cJSON.c'),
                            '-lcrypto', '-lpthread', '-o', str(binary)],
                           check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

