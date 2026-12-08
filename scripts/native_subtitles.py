"""Bounded subtitle fixes, applied after the existing EVO adapters.

Browser addon handoff is deliberately not implemented here: the current media
handoff precedes asynchronous subtitle discovery/selection, and browser embedded
track indices are not a native selection contract. Do not infer a choice from
stale DOM tracks or silently change subtitle-off into automatic selection.
"""


TIMING_PARSER = r'''/* External SRT and WebVTT share cues, but VTT permits MM:SS.mmm.
 * Parse each endpoint independently: a cue can cross the one-hour boundary.
 * Missing timestamps and malformed fractions must not become time zero. */
static int prospero_subtitle_parse_timestamp(const char **cursor, double *seconds) {
    const char *p = *cursor;
    unsigned first = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        if (++digits > 6) return 0;
        first = first * 10 + (unsigned)(*p++ - '0');
    }
    if (digits < 1 || *p++ != ':') return 0;
    if (p[0] < '0' || p[0] > '9' || p[1] < '0' || p[1] > '9') return 0;
    unsigned middle = (unsigned)(p[0] - '0') * 10 + (unsigned)(p[1] - '0');
    p += 2;
    unsigned hour = 0, minute = first, second = middle;
    if (*p == ':') {
        p++;
        if (p[0] < '0' || p[0] > '9' || p[1] < '0' || p[1] > '9') return 0;
        hour = first;
        minute = middle;
        second = (unsigned)(p[0] - '0') * 10 + (unsigned)(p[1] - '0');
        p += 2;
    } else if (digits != 2) {
        return 0;
    }
    if (minute > 59 || second > 59 || (*p != '.' && *p != ',')) return 0;
    p++;
    unsigned millisecond = 0;
    for (int i = 0; i < 3; i++) {
        if (*p < '0' || *p > '9') return 0;
        millisecond = millisecond * 10 + (unsigned)(*p++ - '0');
    }
    if (*p && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') return 0;
    *seconds = hour * 3600.0 + minute * 60.0 + second + millisecond / 1000.0;
    *cursor = p;
    return 1;
}

static int prospero_subtitle_parse_timing(
    const char *line,
    double *start_seconds,
    double *end_seconds
) {
    const char *p = line;
    while (*p == ' ' || *p == '\t') p++;
    if (!prospero_subtitle_parse_timestamp(&p, start_seconds)) return 0;
    while (*p == ' ' || *p == '\t') p++;
    if (strncmp(p, "-->", 3)) return 0;
    p += 3;
    while (*p == ' ' || *p == '\t') p++;
    if (!prospero_subtitle_parse_timestamp(&p, end_seconds)) return 0;
    /* WebVTT cue settings may follow the end timestamp. */
    return *end_seconds >= *start_seconds;
}


'''

CLEAN_LINE_HELPER = r'''static int prospero_subtitle_ascii_ieq(const char *s, const char *lit, size_t n) {
    for (size_t i = 0; i < n; i++) {
        unsigned char a = (unsigned char)s[i];
        unsigned char b = (unsigned char)lit[i];
        if (!a) return 0;
        if (a >= 'A' && a <= 'Z') a = (unsigned char)(a + ('a' - 'A'));
        if (b >= 'A' && b <= 'Z') b = (unsigned char)(b + ('a' - 'A'));
        if (a != b) return 0;
    }
    return 1;
}

static int prospero_subtitle_decode_entity(const char *p, size_t *consumed, char *out) {
    if (*p != '&') return 0;
    if (prospero_subtitle_ascii_ieq(p, "&lt;", 4))   { *consumed = 4; *out = '<';  return 1; }
    if (prospero_subtitle_ascii_ieq(p, "&gt;", 4))   { *consumed = 4; *out = '>';  return 1; }
    if (prospero_subtitle_ascii_ieq(p, "&amp;", 5))  { *consumed = 5; *out = '&';  return 1; }
    if (prospero_subtitle_ascii_ieq(p, "&nbsp;", 6)) { *consumed = 6; *out = ' ';  return 1; }
    if (prospero_subtitle_ascii_ieq(p, "&quot;", 6)) { *consumed = 6; *out = '"';  return 1; }
    if (prospero_subtitle_ascii_ieq(p, "&apos;", 6)) { *consumed = 6; *out = '\''; return 1; }
    if (p[1] == '#') {
        size_t i = 2;
        unsigned val = 0;
        int digits = 0;
        if (p[i] == 'x' || p[i] == 'X') {
            i++;
            while (p[i] && digits < 6) {
                unsigned char c = (unsigned char)p[i];
                unsigned d;
                if (c >= '0' && c <= '9') d = (unsigned)(c - '0');
                else if (c >= 'a' && c <= 'f') d = (unsigned)(10 + c - 'a');
                else if (c >= 'A' && c <= 'F') d = (unsigned)(10 + c - 'A');
                else break;
                val = (val << 4) | d;
                digits++;
                i++;
            }
        } else {
            while (p[i] >= '0' && p[i] <= '9' && digits < 7) {
                val = val * 10u + (unsigned)(p[i] - '0');
                digits++;
                i++;
            }
        }
        if (digits > 0 && p[i] == ';') {
            if (val == 160u) { *consumed = i + 1; *out = ' '; return 1; }
            if (val >= 32u && val <= 126u) { *consumed = i + 1; *out = (char)val; return 1; }
        }
    }
    return 0;
}

static int prospero_subtitle_is_known_tag_name(const char *s, size_t len) {
    static const char *const kTags[] = {
        "i", "b", "u", "s", "p", "c", "v", "br", "rt", "rb", "rp",
        "font", "span", "ruby", "lang"
    };
    for (size_t i = 0; i < sizeof(kTags) / sizeof(kTags[0]); i++) {
        size_t tlen = strlen(kTags[i]);
        if (len == tlen && prospero_subtitle_ascii_ieq(s, kTags[i], tlen))
            return 1;
    }
    return 0;
}

static int prospero_subtitle_is_angle_tag(const char *p, size_t *end_offset, int *is_br) {
    *is_br = 0;
    if (p[0] != '<') return 0;
    size_t pos = 1;
    int had_space = 0;
    while (p[pos] == ' ' || p[pos] == '\t') { had_space = 1; pos++; }
    int closing = 0;
    if (p[pos] == '/') {
        closing = 1;
        pos++;
        while (p[pos] == ' ' || p[pos] == '\t') { had_space = 1; pos++; }
    }
    unsigned char c1 = (unsigned char)p[pos];
    int kind = 0; /* 1 = HTML/VTT tag, 2 = VTT timestamp tag */
    if ((c1 >= 'A' && c1 <= 'Z') || (c1 >= 'a' && c1 <= 'z') || (!closing && !had_space && c1 == '!')) {
        kind = 1;
    } else if (!closing && !had_space && c1 >= '0' && c1 <= '9') {
        kind = 2;
    }
    if (!kind) return 0;
    size_t name_start = pos;
    size_t name_end = pos;
    if (kind == 1) {
        while ((p[name_end] >= 'A' && p[name_end] <= 'Z') ||
               (p[name_end] >= 'a' && p[name_end] <= 'z')) {
            name_end++;
        }
        if (had_space && !prospero_subtitle_is_known_tag_name(p + name_start, name_end - name_start))
            return 0;
    }
    for (size_t k = pos; p[k] && p[k] != '\n' && p[k] != '\r' && p[k] != '<'; k++) {
        if (p[k] == '>') {
            if (kind == 1 && had_space) {
                for (size_t j = name_end; j < k; j++) {
                    if (p[j] != ' ' && p[j] != '\t' && p[j] != '/') return 0;
                }
            }
            if (kind == 2) {
                int has_colon = 0;
                for (size_t j = 1; j < k; j++) {
                    unsigned char ch = (unsigned char)p[j];
                    if (ch == ':') has_colon = 1;
                    else if (!((ch >= '0' && ch <= '9') || ch == '.')) return 0;
                }
                if (!has_colon) return 0;
            }
            if (kind == 1 && !closing && (name_end - name_start) == 2 &&
                prospero_subtitle_ascii_ieq(p + name_start, "br", 2)) {
                unsigned char next = (unsigned char)p[name_end];
                if (next == '>' || next == '/' || next == ' ' || next == '\t')
                    *is_br = 1;
            }
            *end_offset = k;
            return 1;
        }
    }
    return 0;
}

static void prospero_subtitle_clean_line(
    const char *input,
    char *output,
    size_t output_size
) {
    if (!input || !output || output_size == 0) {
        return;
    }

    /* Decode HTML entities (up to 3 passes for double-encoded &amp;lt;i&amp;gt;)
     * so escaped tags are stripped alongside raw tags instead of showing literally. */
    char buf_a[1536];
    char buf_b[1536];
    const char *src = input;
    char *decoded = buf_a;
    for (int pass = 0; pass < 3; pass++) {
        char *dst = (pass % 2 == 0) ? buf_a : buf_b;
        size_t dlen = 0;
        int changed = 0;
        for (size_t i = 0; src[i] && dlen + 1 < sizeof(buf_a); i++) {
            size_t consumed = 0;
            char ch = 0;
            if (prospero_subtitle_decode_entity(src + i, &consumed, &ch)) {
                dst[dlen++] = ch;
                i += consumed - 1;
                changed = 1;
                continue;
            }
            dst[dlen++] = src[i];
        }
        dst[dlen] = 0;
        decoded = dst;
        src = dst;
        if (!changed) break;
    }

    size_t write_index = 0;

    for (size_t index = 0; decoded[index] && write_index + 1 < output_size; index++) {
        unsigned char value = (unsigned char)decoded[index];

        if (value == '\r') {
            continue;
        }

        if (value == '<') {
            size_t tag_end = 0;
            int is_br = 0;
            if (prospero_subtitle_is_angle_tag(decoded + index, &tag_end, &is_br)) {
                if (is_br) output[write_index++] = '\n';
                index += tag_end;
                continue;
            }
        }

        if (value == '{') {
            size_t close = 0;
            for (size_t k = index + 1; decoded[k] && decoded[k] != '\n' && decoded[k] != '\r'; k++) {
                if (decoded[k] == '}') {
                    close = k;
                    break;
                }
            }
            if (close) {
                index = close;
                continue;
            }
        }

        if (value == '\\') {
            if (decoded[index + 1] == 'N' || decoded[index + 1] == 'n') {
                output[write_index++] = '\n';
                index++;
                continue;
            }
            if (decoded[index + 1] == 'h') {
                output[write_index++] = ' ';
                index++;
                continue;
            }
        }

        if (value == 0xE2 && (unsigned char)decoded[index + 1] == 0x80) {
            unsigned char third = (unsigned char)decoded[index + 2];
            if (third == 0x98 || third == 0x99) {
                output[write_index++] = '\'';
                index += 2;
                continue;
            }
            if (third == 0x9C || third == 0x9D) {
                output[write_index++] = '"';
                index += 2;
                continue;
            }
            if (third == 0x93 || third == 0x94) {
                output[write_index++] = '-';
                index += 2;
                continue;
            }
            if (third == 0xA6) {
                if (write_index + 3 < output_size) {
                    output[write_index++] = '.';
                    output[write_index++] = '.';
                    output[write_index++] = '.';
                }
                index += 2;
                continue;
            }
        }

        if (value == 0xC2 && (unsigned char)decoded[index + 1] == 0xA0) {
            output[write_index++] = ' ';
            index++;
            continue;
        }

        if (value == '\t') {
            value = ' ';
        }

        output[write_index++] = (char)value;
    }

    output[write_index] = 0;
    prospero_subtitle_trim(output);
}
'''

BITMAP_MERGE_OLD = r'''    /* Index 0 of the composed box is left transparent; each rect brings its own
     * palette, so the cue keeps one merged palette: rect k's entries are
     * re-numbered only when two rects disagree (rare - one PDS serves a set). */
    memset(cue->palette, 0, sizeof cue->palette);
    int palette_from = -1;

    for (unsigned int i = 0; i < subtitle->num_rects; i++) {
        const AVSubtitleRect *r = subtitle->rects[i];

        if (
            !r || r->type != SUBTITLE_BITMAP ||
            !r->data[0] || !r->data[1] ||
            r->w <= 0 || r->h <= 0
        ) {
            continue;
        }

        const uint32_t *palette =
            (const uint32_t *)r->data[1];
        const int colors = r->nb_colors > 0 && r->nb_colors <= 256 ? r->nb_colors : 256;

        if (palette_from < 0) {
            /* The palette is 0xAARRGGBB; the frame wants R,G,B,A bytes. */
            for (int k = 0; k < colors; k++) {
                const uint32_t c = palette[k];
                cue->palette[k] =
                    (c & 0xff000000u) |
                    ((c & 0x000000ffu) << 16) |
                    (c & 0x0000ff00u) |
                    ((c >> 16) & 0xffu);
            }
            palette_from = (int)i;
        }

        for (int row = 0; row < r->h; row++) {
            const uint8_t *src =
                r->data[0] + (size_t)row * (size_t)r->linesize[0];

            uint8_t *dst =
                index +
                (size_t)(r->y - min_y + row) * (size_t)w +
                (size_t)(r->x - min_x);

            memcpy(dst, src, (size_t)r->w);
        }
    }

    cue->start_seconds = start_seconds;
    cue->end_seconds = end_seconds;
    cue->x = min_x;
    cue->y = min_y;
    cue->w = w;
    cue->h = h;
    cue->canvas_w = canvas_w > 0 ? canvas_w : 1920;
    cue->canvas_h = canvas_h > 0 ? canvas_h : 1080;'''

BITMAP_MERGE_NEW = r'''    /* Reserve index 0 as transparent so calloc(bytes, 1) leaves gaps clear,
     * remap every rect's own palette into cue->palette, and skip transparent
     * pixels so overlapping rects never erase an earlier line. */
    memset(cue->palette, 0, sizeof cue->palette);
    int palette_used = 1;

    for (unsigned int i = 0; i < subtitle->num_rects; i++) {
        const AVSubtitleRect *r = subtitle->rects[i];

        if (
            !r || r->type != SUBTITLE_BITMAP ||
            !r->data[0] || !r->data[1] ||
            r->w <= 0 || r->h <= 0
        ) {
            continue;
        }

        const uint32_t *palette = (const uint32_t *)r->data[1];
        const int colors = r->nb_colors > 0 && r->nb_colors <= 256 ? r->nb_colors : 256;
        uint8_t remap[256];
        memset(remap, 0, sizeof remap);

        for (int k = 0; k < colors; k++) {
            const uint32_t c = palette[k];
            const uint32_t rgba =
                (c & 0xff000000u) |
                ((c & 0x000000ffu) << 16) |
                (c & 0x0000ff00u) |
                ((c >> 16) & 0xffu);
            if ((rgba >> 24) == 0) {
                remap[k] = 0;
                continue;
            }
            int slot_idx = -1;
            for (int m = 1; m < palette_used; m++) {
                if (cue->palette[m] == rgba) {
                    slot_idx = m;
                    break;
                }
            }
            if (slot_idx < 0 && palette_used < 256) {
                slot_idx = palette_used++;
                cue->palette[slot_idx] = rgba;
            }
            if (slot_idx < 0) {
                unsigned best_dist = ~0u;
                slot_idx = 1;
                for (int m = 1; m < 256; m++) {
                    const uint32_t e = cue->palette[m];
                    int dr = (int)(rgba & 0xffu) - (int)(e & 0xffu);
                    int dg = (int)((rgba >> 8) & 0xffu) - (int)((e >> 8) & 0xffu);
                    int db = (int)((rgba >> 16) & 0xffu) - (int)((e >> 16) & 0xffu);
                    int da = (int)((rgba >> 24) & 0xffu) - (int)((e >> 24) & 0xffu);
                    unsigned dist = (unsigned)(dr * dr + dg * dg + db * db + da * da);
                    if (dist < best_dist) {
                        best_dist = dist;
                        slot_idx = m;
                    }
                }
            }
            remap[k] = (uint8_t)slot_idx;
        }

        for (int row = 0; row < r->h; row++) {
            const uint8_t *src =
                r->data[0] + (size_t)row * (size_t)r->linesize[0];
            uint8_t *dst =
                index +
                (size_t)(r->y - min_y + row) * (size_t)w +
                (size_t)(r->x - min_x);
            for (int col = 0; col < r->w; col++) {
                const uint8_t mapped = remap[src[col]];
                if (mapped != 0) {
                    dst[col] = mapped;
                }
            }
        }
    }

    cue->start_seconds = start_seconds;
    cue->end_seconds = end_seconds;
    cue->x = min_x;
    cue->y = min_y;
    cue->w = w;
    cue->h = h;
    cue->canvas_w = canvas_w > 0 ? canvas_w : 1920;
    cue->canvas_h = canvas_h > 0 ? canvas_h : 1080;
    if (max_x > cue->canvas_w) cue->canvas_w = max_x;
    if (max_y > cue->canvas_h) cue->canvas_h = max_y;'''

EMBEDDED_TEXT_AT_OLD = r'''    const ProsperoEmbeddedSubtitleCue *
        selected = NULL;

    for (
        int offset = 0;
        offset <
            *slot->count;
        offset++
    ) {
        int index =
            (
                slot->head +
                offset
            ) %
            PROSPERO_EMBEDDED_SUBTITLE_MAX_CUES;

        const ProsperoEmbeddedSubtitleCue *cue =
            &slot->cues[
                index
            ];

        if (
            position >= cue->start_seconds &&
            position <= cue->end_seconds
        ) {
            if (
                !selected ||
                cue->start_seconds >
                    selected->start_seconds
            ) {
                selected = cue;
            }
        }
    }

    if (selected) {
        snprintf(
            output,
            output_size,
            "%s",
            selected->text
        );
    }'''

EMBEDDED_TEXT_AT_NEW = r'''    const ProsperoEmbeddedSubtitleCue *active[4];
    int active_count = 0;

    for (
        int offset = 0;
        offset <
            *slot->count;
        offset++
    ) {
        int index =
            (
                slot->head +
                offset
            ) %
            PROSPERO_EMBEDDED_SUBTITLE_MAX_CUES;

        const ProsperoEmbeddedSubtitleCue *cue =
            &slot->cues[
                index
            ];

        if (
            position >= cue->start_seconds &&
            position <= cue->end_seconds &&
            cue->text[0]
        ) {
            int dup = 0;
            for (int k = 0; k < active_count; k++) {
                if (strcmp(active[k]->text, cue->text) == 0) {
                    dup = 1;
                    break;
                }
            }
            if (!dup) {
                if (active_count < 4) {
                    active[active_count++] = cue;
                } else {
                    memmove(&active[0], &active[1], 3 * sizeof(active[0]));
                    active[3] = cue;
                }
            }
        }
    }

    for (int k = 0; k < active_count; k++) {
        prospero_subtitle_append_text(
            output,
            output_size,
            active[k]->text
        );
    }'''

EXTERNAL_ACTIVE_CUE_OLD = r'''const ProsperoSubtitleCue *
prospero_subtitle_active_cue(
    double position
) {
    int low = 0;
    int high =
        prospero_subtitle_count - 1;

    while (low <= high) {
        int middle =
            low + (high - low) / 2;

        const ProsperoSubtitleCue *cue =
            &prospero_subtitle_cues[middle];

        if (
            position <
            cue->start_seconds
        ) {
            high = middle - 1;
        } else if (
            position >
            cue->end_seconds
        ) {
            low = middle + 1;
        } else {
            return cue;
        }
    }

    return NULL;
}'''

EXTERNAL_ACTIVE_CUE_NEW = r'''const ProsperoSubtitleCue *
prospero_subtitle_active_cue(
    double position
) {
    static ProsperoSubtitleCue combined;
    const ProsperoSubtitleCue *active[4];
    int active_count = 0;

    for (int i = 0; i < prospero_subtitle_count; i++) {
        const ProsperoSubtitleCue *cue = &prospero_subtitle_cues[i];
        if (
            position >= cue->start_seconds &&
            position <= cue->end_seconds &&
            cue->text[0]
        ) {
            int dup = 0;
            for (int k = 0; k < active_count; k++) {
                if (strcmp(active[k]->text, cue->text) == 0) {
                    dup = 1;
                    break;
                }
            }
            if (!dup) {
                if (active_count < 4) {
                    active[active_count++] = cue;
                } else {
                    memmove(&active[0], &active[1], 3 * sizeof(active[0]));
                    active[3] = cue;
                }
            }
        }
    }

    if (active_count == 0) {
        return NULL;
    }
    if (active_count == 1) {
        return active[0];
    }

    combined.start_seconds = active[0]->start_seconds;
    combined.end_seconds = active[0]->end_seconds;
    combined.text[0] = 0;
    for (int k = 0; k < active_count; k++) {
        if (active[k]->start_seconds < combined.start_seconds)
            combined.start_seconds = active[k]->start_seconds;
        if (active[k]->end_seconds > combined.end_seconds)
            combined.end_seconds = active[k]->end_seconds;
        prospero_subtitle_append_text(combined.text, sizeof(combined.text), active[k]->text);
    }
    return &combined;
}'''

SIDECAR_SELECTION = '''    /* A matching .srt next to the file is the track to show, when the user
     * asked for subtitles on their own (Settings > Auto Subtitles) and did not
     * just pick an embedded track. The setting was saved but never applied, so
     * a sidecar loaded and stayed off. */
    if (prospero_subtitle_count > 0 && prospero_subtitle_requested_stream < 0) {
        auto settings = Application::getInstance().getSettingsService();
        if (!settings || settings->isAutoSubtitlesEnabled()) {
            prospero_subtitle_select_primary(-1);
            EVO_LOGI("subtitles", "sidecar on: %d cues", prospero_subtitle_count);
        }
    }
'''

REMOTE_WRITE = '''                std::fwrite(body, 1, blen, f);
                std::fclose(f);
                prospero_subtitle_load_external(tmp);'''

REMOTE_WRITE_CHECKED = '''                const bool complete = std::fwrite(body, 1, blen, f) == blen;
                const bool closed = std::fclose(f) == 0;
                if (complete && closed)
                    prospero_subtitle_load_external(tmp);'''


def _replace(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError('Pinned external subtitle anchor changed')
    return source.replace(old, new)


def patch_primary_selection(source):
    """Refill a newly opened primary through the existing single-reader seek."""
    source = _replace(source, '#include "evo_subtitle.h"',
                      '#include "evo_subtitle.h"\n#include "evo_demux.h"\n#include "evo_playback.h"')
    start = 'static int prospero_sub_slot_start(\n'
    end = 'int prospero_embedded_subtitle_open(\n'
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError('Pinned subtitle slot anchors changed')
    before, tail = source.split(start)
    slot, after = tail.split(end)
    # Prepare the replacement decoder without disturbing the working track.
    # A missing decoder / invalid codec parameters must not clear its cues or
    # discard a secondary that the primary intended to take over.
    slot = _replace(slot, '''    prospero_sub_slot_close(slot);

    pthread_mutex_lock(
        &slot->state_mutex
    );

    *slot->stream_index = stream_index;
    slot->codec_id = codec_id;

    if (slot == SUB_PRIMARY) {
        dbg_sub_cid = (int)codec_id;
    }
''', '    AVCodecContext *context = NULL;\n')
    slot = _replace(slot, '        AVCodecContext *context = NULL;\n', '')
    slot = _replace(slot, '''            *slot->stream_index = -1;
            slot->codec_id = AV_CODEC_ID_NONE;

            pthread_mutex_unlock(
                &slot->state_mutex
            );

''', '')
    slot = _replace(slot, '''        *slot->ctx = context;
    }

    pthread_mutex_unlock(
        &slot->state_mutex
    );
''', '''    }

    /* Commit only after decoder preparation succeeds. */
    prospero_sub_slot_close(slot);
    pthread_mutex_lock(&slot->state_mutex);
    *slot->ctx = context;
    *slot->stream_index = stream_index;
    slot->codec_id = codec_id;
    if (slot == SUB_PRIMARY) dbg_sub_cid = (int)codec_id;
    pthread_mutex_unlock(&slot->state_mutex);
''')
    source = before + start + slot + end + after
    source = _replace(source, ' * decoder its codec needs and start following the stream. Returns 1, or 0 with\n * the slot left closed. `title` heads the toast.',
                      ' * decoder its codec needs and start following the stream. Returns 1, or 0 with\n * the previous slot unchanged. `title` heads the toast.')
    source = _replace(source, ''' * index. In place, exactly as the secondary switches: the demuxer already
 * delivers every subtitle stream, and the decoder for the new track's codec
 * is opened under the slot's lock.''', ''' * index. The demuxer decodes only selected streams and may be minutes ahead
 * of presentation. After opening a different embedded track, ask that same
 * reader to seek to the presentation clock so its current cues are reread.
 * Decoder replacement is committed under the slot's lock.''')
    start = 'int prospero_subtitle_select_primary(int track) {\n'
    end = '/* PROSPERO_SECONDARY_SUBTITLE_END */'
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError('Pinned primary subtitle anchors changed')
    before, tail = source.split(start)
    selection, after = tail.split(end)
    selection = _replace(selection, '''        prospero_subtitle_use_external = 1;
        prospero_subtitle_enabled = 1;
''', '''        prospero_subtitle_use_external = 1;
        prospero_subtitle_enabled = 1;
        prospero_subtitle_requested_stream = -1;
''')
    selection = _replace(selection, '''    if (track == prospero_secondary_subtitle_stream_index) {
        prospero_secondary_drop();
    }

    prospero_subtitle_use_external = 0;
    prospero_subtitle_enabled = 1;

    if (track == prospero_embedded_subtitle_stream_index) {
        return 1;
    }

    return prospero_sub_slot_start(
        SUB_PRIMARY,
        play_fmt,
        track,
        "EMBEDDED SUBTITLES"
    );
''', '''    const int changed = track != prospero_embedded_subtitle_stream_index;
    if (changed && !prospero_sub_slot_start(
            SUB_PRIMARY, play_fmt, track, "EMBEDDED SUBTITLES")) {
        return 0;
    }

    if (track == prospero_secondary_subtitle_stream_index) {
        prospero_secondary_drop();
    }

    prospero_subtitle_use_external = 0;
    prospero_subtitle_enabled = 1;
    prospero_subtitle_requested_stream = track;

    /* An unchanged slot retains its cues, even when returning from external.
     * Capture pause before the request: queuing a seek itself pauses playback.
     * The clock is relative to the last seek/resume, but the request is absolute.
     * The demuxer owns the seek/reset/refill and restores this pause state. */
    if (changed) {
        const int restore_paused = player_paused;
        return prospero_request_inplace_seek(
            resume_base_offset_seconds + evo_pb_position_s(), restore_paused);
    }
    return 1;
''')
    return before + start + selection + end + after


OSD_WRAP_HELPER = r'''/* Wrap subtitle lines to match playback.rcss (1560 px) so long single-line
 * cues wrap onto multiple centered lines instead of clipping off screen. */
std::vector<std::string> wrap_caption_lines(
    const ui::FontRef &font, const std::vector<std::string> &in, float sz, float max_w)
{
    std::vector<std::string> out;
    auto push_broken = [&](const std::string &word) {
        std::string cur;
        for (std::size_t i = 0; i < word.size();) {
            const unsigned char c = static_cast<unsigned char>(word[i]);
            std::size_t n = 1;
            if ((c & 0xe0) == 0xc0) n = 2;
            else if ((c & 0xf0) == 0xe0) n = 3;
            else if ((c & 0xf8) == 0xf0) n = 4;
            if (i + n > word.size()) n = word.size() - i;
            std::string next = cur + word.substr(i, n);
            if (!cur.empty() && font.measure(next, sz) > max_w) {
                out.push_back(cur);
                cur = word.substr(i, n);
            } else {
                cur = std::move(next);
            }
            i += n;
        }
        if (!cur.empty()) out.push_back(cur);
    };
    for (const std::string &raw : in) {
        if (raw.empty() || font.measure(raw, sz) <= max_w) {
            if (!raw.empty()) out.push_back(raw);
            continue;
        }
        std::string line;
        std::size_t pos = raw.find_first_not_of(" \t");
        while (pos != std::string::npos) {
            const std::size_t end = raw.find_first_of(" \t", pos);
            const std::string word = raw.substr(pos, end == std::string::npos ? end : end - pos);
            const std::string cand = line.empty() ? word : line + " " + word;
            if (!line.empty() && font.measure(cand, sz) > max_w) {
                out.push_back(line);
                line.clear();
                if (font.measure(word, sz) > max_w) push_broken(word);
                else line = word;
            } else if (line.empty() && font.measure(word, sz) > max_w) {
                push_broken(word);
            } else {
                line = cand;
            }
            pos = end == std::string::npos ? end : raw.find_first_not_of(" \t", end);
        }
        if (!line.empty()) out.push_back(line);
    }
    return out;
}

std::vector<std::string> split_lines(const char *text)'''


def patch_osd_source(source):
    """Word-wrap HUI captions to 1560 px so long single-line cues stay on screen."""
    source = _replace(source, 'std::vector<std::string> split_lines(const char *text)', OSD_WRAP_HELPER)
    return _replace(source, '''    if (!sub_lines_.empty())
        top = block(sub_lines_, bottom, size, kWhite);
    if (!sub2_lines_.empty())
    {
        const Color ink = kSub2[std::clamp(raw_.subtitle2_color, 0, 2)];
        const float sz2 = size * 0.85f;
        if (raw_.subtitle2_position == 1)
            block(sub2_lines_, 120.0f + static_cast<float>(sub2_lines_.size()) * sz2 * 1.25f, sz2, ink);
        else
            block(sub2_lines_, top - 12.0f, sz2, ink);
    }''', '''    if (!sub_lines_.empty())
    {
        const auto wrapped = wrap_caption_lines(font, sub_lines_, size, 1560.0f);
        if (!wrapped.empty())
            top = block(wrapped, bottom, size, kWhite);
    }
    if (!sub2_lines_.empty())
    {
        const Color ink = kSub2[std::clamp(raw_.subtitle2_color, 0, 2)];
        const float sz2 = size * 0.85f;
        const auto wrapped2 = wrap_caption_lines(font, sub2_lines_, sz2, 1560.0f);
        if (!wrapped2.empty())
        {
            if (raw_.subtitle2_position == 1)
                block(wrapped2, 120.0f + static_cast<float>(wrapped2.size()) * sz2 * 1.25f, sz2, ink);
            else
                block(wrapped2, top - 12.0f, sz2, ink);
        }
    }''')


def patch_subtitle_source(source):
    """Fix primary selection, external timing, markup cleaning, PGS merge, and overlapping cues."""
    source = patch_primary_selection(source)
    source = _replace(source, '''        codec_id == AV_CODEC_ID_SUBRIP ||
        codec_id == AV_CODEC_ID_ASS ||''', '''        codec_id == AV_CODEC_ID_SUBRIP ||
        codec_id == AV_CODEC_ID_SRT ||
        codec_id == AV_CODEC_ID_TEXT ||
        codec_id == AV_CODEC_ID_ASS ||''')
    source = _replace(source, '    if (codec_id != AV_CODEC_ID_SUBRIP) {',
                      '    if (codec_id != AV_CODEC_ID_SUBRIP && codec_id != AV_CODEC_ID_SRT && codec_id != AV_CODEC_ID_TEXT) {')
    source = _replace(source, '''    if (
        slot->codec_id ==
        AV_CODEC_ID_SUBRIP
    ) {''', '''    if (
        slot->codec_id == AV_CODEC_ID_SUBRIP ||
        slot->codec_id == AV_CODEC_ID_SRT ||
        slot->codec_id == AV_CODEC_ID_TEXT
    ) {''')
    source = _replace(source, '''    while (
        text[start] == ' ' ||
        text[start] == '\\t'
    ) {''', '''    while (
        text[start] == ' ' ||
        text[start] == '\\t' ||
        text[start] == '\\r' ||
        text[start] == '\\n'
    ) {''')
    source = _replace(source, '''    while (t->text[t->pos] && n + 1 < size) {
        char c = t->text[t->pos++];

        line[n++] = c;

        if (c == '\\n') {
            break;
        }
    }''', '''    while (t->text[t->pos] && n + 1 < size) {
        char c = t->text[t->pos++];

        if (c == '\\r') {
            if (t->text[t->pos] == '\\n') t->pos++;
            line[n++] = '\\n';
            break;
        }

        line[n++] = c;

        if (c == '\\n') {
            break;
        }
    }''')
    source = _replace(source, BITMAP_MERGE_OLD, BITMAP_MERGE_NEW)
    source = _replace(source, EMBEDDED_TEXT_AT_OLD, EMBEDDED_TEXT_AT_NEW)
    source = _replace(source, EXTERNAL_ACTIVE_CUE_OLD, EXTERNAL_ACTIVE_CUE_NEW)
    start = 'static int prospero_subtitle_parse_timing(\n'
    end = 'static void prospero_subtitle_clean_line(\n'
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError('Pinned external subtitle parser changed')
    before, tail = source.split(start)
    old, after = tail.split(end)
    if '"%d:%d:%d%c%d --> %d:%d:%d%c%d"' not in old:
        raise RuntimeError('Pinned external subtitle timing format changed')
    source = before + TIMING_PARSER + end + after
    clean_start = 'static void prospero_subtitle_clean_line(\n'
    clean_end = '\n\nstatic void prospero_subtitle_append_text(\n'
    if source.count(clean_start) != 1 or source.count(clean_end) != 1:
        raise RuntimeError('Pinned subtitle cleaner anchor changed')
    before, tail = source.split(clean_start)
    _, after = tail.split(clean_end)
    return before + CLEAN_LINE_HELPER + clean_end + after


def patch_controller_source(source):
    """Apply the existing auto/embedded policy after both sidecar load paths."""
    source = _replace(source, SIDECAR_SELECTION, '')
    source = _replace(source, REMOTE_WRITE, REMOTE_WRITE_CHECKED)
    anchor = '    /*\n     * AUTO SUBTITLES: a new file starts with subtitles on or off as the\n'
    selection = SIDECAR_SELECTION.replace(
        'A matching .srt next to the file is the track to show',
        'A successfully loaded local or remote sidecar is the track to show')
    return _replace(source, anchor, selection + anchor)


def patch_native(app):
    """Invoke after polish.apply; app is EVO's projects/evoplayer directory."""
    subtitle = app / 'media/src/evo_subtitle.c'
    controller = app / 'core/src/services/PlaybackController.cpp'
    osd = app / 'ui_kit/src/evo_hui_osd.cpp'
    # Validate all transformations before writing any generated source.
    subtitle_text = patch_subtitle_source(subtitle.read_text())
    controller_text = patch_controller_source(controller.read_text())
    osd_text = patch_osd_source(osd.read_text())
    subtitle.write_text(subtitle_text)
    controller.write_text(controller_text)
    osd.write_text(osd_text)
