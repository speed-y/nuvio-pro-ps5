/* Shared wire constants for Nuvio Pro PS5 in-app self-update.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Protocol and out-of-sandbox staging flow adapted from
 * ps5-native-app-boilerplate / animatian112/ytps5-sponsorblock (GPL-3.0-or-later).
 * The loader connection stays open for section-bounded loaders, matching
 * ProsperoStore. Loaders that read until EOF still use a one-time rendezvous.
 */
#ifndef NUVIO_PS5_SELF_UPDATE_PROTOCOL_H
#define NUVIO_PS5_SELF_UPDATE_PROTOCOL_H

#define SELF_UPDATE_MAGIC "PSU1"
#define SELF_UPDATE_LOADER_BANNER "PSU1-LOADER"
#ifndef SELF_UPDATE_LOADER_WAIT_MS
#define SELF_UPDATE_LOADER_WAIT_MS 8000
#endif
#define SELF_UPDATE_LINE 512u
#define SELF_UPDATE_PIECE (1u << 20)
#define SELF_UPDATE_CHUNK (64u << 10)
#define SELF_UPDATE_MIN_ARCHIVE (1ull << 20)
#define SELF_UPDATE_MAX_ARCHIVE (512ull << 20)
#define SELF_UPDATE_MAX_UNPACKED (1024ull << 20)
#define SELF_UPDATE_MAX_ENTRIES 4096u
#ifndef SELF_UPDATE_LOADER_PORT
#define SELF_UPDATE_LOADER_PORT 9021
#endif

#ifndef SELF_UPDATE_HELPER_PATH
#define SELF_UPDATE_HELPER_PATH "/app0/self-updater.elf"
#endif

#ifndef SELF_UPDATE_PARAM_PATH
#define SELF_UPDATE_PARAM_PATH "/app0/sce_sys/param.json"
#endif

#ifndef SELF_UPDATE_RENDEZVOUS_PATH
#define SELF_UPDATE_RENDEZVOUS_PATH "/data/nuvio/self-update.rendezvous"
#endif

#endif
