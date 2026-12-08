"""Port-owned playback lifetime fixes, applied after the EVO shell adapters."""
from pathlib import Path
import re

HERE = Path(__file__).parent


def patch_native(app):
    from polish import replace
    audio = app/'media/src/evo_audio_out.c'
    text = audio.read_text()
    # One iteration owns every packet/frame it pops and frees. The seek cannot
    # reset its decoder, resampler, ring or clock until that iteration exits.
    start = text.index('void *audio_decode_thread_func(void *arg) {')
    body = text.index('    while (audio_decode_thread_running) {', start)
    end = text.index('\n    av_frame_free(&af);', body)
    step = text[body + len('    while (audio_decode_thread_running) {'):end]
    if not step.endswith('    }\n') or step.count('continue;') != 5:
        raise RuntimeError('Pinned audio decode iteration changed')
    step = step[:-len('    }\n')].replace('continue;', 'return;')
    step = step.replace('while (audio_decode_thread_running && audio_queue_count > 10)',
        'while (audio_decode_thread_running && !atomic_load(&s_audio_seek_hold) && audio_queue_count > 10)')
    step = step.replace('        AVPacket *pkt = packet_queue_pop(&audio_packet_queue);',
        '        if (atomic_load(&s_audio_seek_hold)) return;\n        AVPacket *pkt = packet_queue_pop(&audio_packet_queue);')
    step = step.replace('while (audio_decode_thread_running && evo_pt_queued_grains() > 64)',
        'while (audio_decode_thread_running && !atomic_load(&s_audio_seek_hold) && evo_pt_queued_grains() > 64)')
    anchor = '\n            if (pkt->pts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {'
    # This indentation uniquely identifies the passthrough path.
    if step.count(anchor) != 1: raise RuntimeError('Pinned passthrough packet ownership changed')
    step = step.replace(anchor,
        '\n            if (atomic_load(&s_audio_seek_hold)) { av_packet_free(&pkt); return; }'+anchor)
    step = step.replace('while (audio_decode_thread_running && avcodec_receive_frame(audio_ctx, af) == 0)',
        'while (audio_decode_thread_running && !atomic_load(&s_audio_seek_hold) && avcodec_receive_frame(audio_ctx, af) == 0)')
    # Valid negative PTS is preroll, not a missing timestamp. Fall back to DTS
    # when a container omits audio packet PTS so seek discard does not drop 2000 packets.
    step = step.replace('''            double pkt_seconds = -1.0;
            if (pkt->pts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0)
                pkt_seconds = (double)pkt->pts *
                    av_q2d(play_fmt->streams[audio_stream_index]->time_base);''',
        '''            const int64_t pkt_ts = (pkt->pts != AV_NOPTS_VALUE) ? pkt->pts : pkt->dts;
            const int has_pts = pkt_ts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0;
            double pkt_seconds = 0.0;
            if (has_pts)
                pkt_seconds = (double)pkt_ts *
                    av_q2d(play_fmt->streams[audio_stream_index]->time_base);''')
    step = step.replace('            if (pkt_seconds >= 0.0) {', '            if (has_pts) {')
    # Anchor first_audio_pts_seconds even when packets/frames only carry DTS or best_effort_timestamp.
    step = step.replace('''            if (pkt->pts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                audio_pts_seconds = (double)pkt->pts *
                    av_q2d(play_fmt->streams[audio_stream_index]->time_base);''',
        '''            const int64_t pt_ts = (pkt->pts != AV_NOPTS_VALUE) ? pkt->pts : pkt->dts;
            if (pt_ts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                audio_pts_seconds = (double)pt_ts *
                    av_q2d(play_fmt->streams[audio_stream_index]->time_base);''')
    step = step.replace('''                        if (pkt->pts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                            audio_pts_seconds = pkt->pts *
                                av_q2d(play_fmt->streams[audio_stream_index]->time_base);''',
        '''                        const int64_t adec_ts = (pkt->pts != AV_NOPTS_VALUE) ? pkt->pts : pkt->dts;
                        if (adec_ts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                            audio_pts_seconds = (double)adec_ts *
                                av_q2d(play_fmt->streams[audio_stream_index]->time_base);''')
    step = step.replace('''                if (af->pts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                    audio_pts_seconds = af->pts * av_q2d(play_fmt->streams[audio_stream_index]->time_base);''',
        '''                int64_t af_ts = (af->pts != AV_NOPTS_VALUE) ? af->pts : af->best_effort_timestamp;
                if (af_ts == AV_NOPTS_VALUE) af_ts = (pkt->pts != AV_NOPTS_VALUE) ? pkt->pts : pkt->dts;
                if (af_ts != AV_NOPTS_VALUE && play_fmt && audio_stream_index >= 0) {
                    audio_pts_seconds = (double)af_ts * av_q2d(play_fmt->streams[audio_stream_index]->time_base);''')
    text = text[:start] + '''static void audio_decode_step(AVFrame *af) {'''+step+'''}

void *audio_decode_thread_func(void *arg) {
    (void)arg;
    AVFrame *af = av_frame_alloc();
    if (!af) return NULL;
    while (audio_decode_thread_running) {
        if (atomic_load(&s_audio_seek_hold)) { usleep(1000); continue; }
        pthread_mutex_lock(&s_audio_decode_mx);
        if (!atomic_load(&s_audio_seek_hold)) audio_decode_step(af);
        pthread_mutex_unlock(&s_audio_decode_mx);
    }
''' + text[end:]
    start = text.index('void *audio_output_thread(void *arg) {')
    body = text.index('    while (audio_thread_running) {', start)
    end = text.index('\n    return NULL;\n}', body) + len('\n    return NULL;\n}')
    step = text[body + len('    while (audio_thread_running) {'):end - len('\n    return NULL;\n}')]
    if not step.endswith('    }') or step.count('continue;') != 3:
        raise RuntimeError('Pinned audio output iteration changed')
    step = step[:-len('    }')].replace('continue;', 'return;')
    step = re.sub(r'\b(video_rel_at_wait|video_stuck_iters)\b', r'(*\1)', step)
    text = text[:start] + '''static void audio_output_step(double *video_rel_at_wait, int *video_stuck_iters) {
    static int16_t silence[AUDIO_BLOCK_SAMPLES * EVO_AUDIO_MAX_CH];
''' + step + '''}

void *audio_output_thread(void *arg) {
    (void)arg;
    double video_rel_at_wait = -1.0;
    int video_stuck_iters = 0;
    while (audio_thread_running) {
        if (atomic_load(&s_audio_seek_hold)) { usleep(1000); continue; }
        pthread_mutex_lock(&s_audio_output_mx);
        if (!atomic_load(&s_audio_seek_hold))
            audio_output_step(&video_rel_at_wait, &video_stuck_iters);
        pthread_mutex_unlock(&s_audio_output_mx);
    }
    return NULL;
}''' + text[end:]
    audio.write_text(text)
    replace(audio, 'int audio_handle = -1;',
        (HERE/'ps5-audio-seek.c').read_text() + '\nint audio_handle = -1;')
    replace(audio, 'while (index < converted && audio_decode_thread_running)',
        'while (index < converted && audio_decode_thread_running && !atomic_load(&s_audio_seek_hold))')
    replace(audio, '''                    audio_decode_thread_running &&
                    audio_queue_count >=''', '''                    audio_decode_thread_running && !atomic_load(&s_audio_seek_hold) &&
                    audio_queue_count >=''')
    replace(audio, '                if (!audio_decode_thread_running) {',
        '                if (!audio_decode_thread_running || atomic_load(&s_audio_seek_hold)) {')
    replace(app/'media/include/evo_audio_out.h', 'void *audio_output_thread(void *arg);',
        '''/* Successful begin holds both workers until end; failure changes no queues. */
int evo_audio_seek_begin(void);
void evo_audio_seek_end(void);
void *audio_output_thread(void *arg);''')
    demux = app/'media/src/evo_demux.c'
    replace(demux, '''    player_paused = 1;
    controls_last_used_ms = now_ms();

    pthread_mutex_lock(
        &prospero_seek_mutex
    );''', '''    player_paused = 1;
    controls_last_used_ms = now_ms();

    /* Arm the video seek-discard gate with the clamped target BEFORE exposing
     * prospero_seek_pending to the demux thread so UI and demux cannot race or
     * disagree on target_pts_us (which otherwise re-arms seek_discarding past
     * EOF and re-pauses the presentation clock after the seek completes). */
    if (g_pp_pb.active) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }

    pthread_mutex_lock(
        &prospero_seek_mutex
    );''')
    replace(demux, '''    pp_playback_notify_seek_begin(
        &g_pp_pb,
        (int64_t)(target_seconds * 1000000.0)
    );''', '''    if (g_pp_pb.active) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }''')
    replace(demux, '''    /*
     * Clear EOF immediately.''', '''    /* Never flush a live decoder or reset a live output completion. */
    if ((video_thread_running && !video_decode_parked) || !evo_audio_seek_begin()) {
        pp_stage_bc("SEEK_PARK", "worker timeout; seek cancelled before reset");
        prospero_seek_in_progress = 0;
        video_decode_hold = 0;
        pp_playback_notify_seek_end(&g_pp_pb, 0, 0, 0);
        if (!restore_paused) pp_playback_resume(&g_pp_pb);
        player_paused = restore_paused ? 1 : 0;
        return 0;
    }
    /*
     * Clear EOF immediately.''')
    replace(demux, '''        if (target_seconds > 0.05)
            audio_seek_discard_until = target_seconds;
        else
            audio_seek_discard_until = -1.0;''',
        '        audio_seek_discard_until = target_seconds;')
    replace(demux, '    prospero_seek_in_progress = 0;\n    video_decode_hold = 0;',
        '    prospero_seek_in_progress = 0;\n    evo_audio_seek_end();\n    video_decode_hold = 0;')
    replace(demux, '''    if (read_result == AVERROR_EOF && media_duration_sec > 0.0) {''',
        '''    if (read_result == AVERROR_EOF && play_fmt->pb->error == 0) {
        const int64_t size = avio_size(play_fmt->pb);
        if (size > 0 && avio_tell(play_fmt->pb) >= size)
            return 1;
    }
    if (read_result == AVERROR_EOF && media_duration_sec > 0.0) {''')
    replace(app/'core/src/services/PlaybackController.cpp',
        '''    m_resumeBaseOffset = targetSeconds;
    resume_base_offset_seconds = targetSeconds;

    int64_t targetUs = static_cast<int64_t>(targetSeconds * 1000000.0);
    if (!prospero_request_inplace_seek(targetSeconds, 0)) {
        /* Refused: nothing will run the seek, so nothing would ever restart the
         * clock a scrub paused. Carry on playing where we are instead. */
        evo_boot_log("seek: request to %.1fs refused - resuming", targetSeconds);
        pp_playback_resume(&g_pp_pb);
        return;
    }
    pp_playback_notify_seek_begin(&g_pp_pb, targetUs);''',
        '''    // The demuxer publishes the base only after a successful seek.
    // A refused request or worker timeout must retain the measured position.
    // An accepted in-place seek resumes the engine (restore_paused=0), so keep
    // the playback FSM aligned with Playing; a refused seek while paused must
    // leave the clock paused. prospero_request_inplace_seek arms seek_discarding
    // with the clamped target before publishing prospero_seek_pending.
    const bool wasPaused = isPaused();
    if (!prospero_request_inplace_seek(targetSeconds, 0)) {
        evo_boot_log("seek: request to %.1fs refused - %s", targetSeconds,
            wasPaused ? "staying paused" : "resuming");
        if (!wasPaused) pp_playback_resume(&g_pp_pb);
        return;
    }
    if (wasPaused) m_playbackFsm.postEvent(PlaybackEvent::Play);''')
    patch_worker_start(app)
    patch_track_reopen(app)
    patch_av_seek_sync(app)


def patch_av_seek_sync(app):
    """Fix upstream EVO post-seek A/V desync:
    1. Anchor audio media clock on first_audio_pts_seconds relative to
       first_video_pts_seconds instead of assuming both start at the same PTS.
    2. Re-arm pp_playback seek_discarding and clear stale display_pts_us AFTER
       both video and audio workers are parked, preventing pre-seek frames from
       clearing the discard gate on backward seeks."""
    from polish import replace
    replace(app/'media/include/evo_playback.h',
        'int  evo_av_get_audio_delay_ms(void);',
        'int  evo_av_get_audio_delay_ms(void);\ndouble evo_av_audio_pts_offset_sec(void);')
    pb = app/'media/src/evo_playback.c'
    replace(pb, '''int64_t evo_audio_master_media_us(void *user)
{
    (void)user;
    if (audio_stream_index < 0 || audio_handle < 1 || audio_clock_seconds < 0.05)
        return -1;
    if (first_video_pts_seconds < 0.0)
        return -1;
    int64_t us = (int64_t)(first_video_pts_seconds * 1000000.0) +
                 (int64_t)(audio_clock_seconds * 1000000.0) +
                 ((int64_t)s_audio_delay_ms * 1000);
    return (us < 0) ? 0 : us;
}''', '''double evo_av_audio_pts_offset_sec(void)
{
    if (first_audio_pts_seconds >= 0.0 && first_video_pts_seconds >= 0.0) {
        double diff = first_audio_pts_seconds - first_video_pts_seconds;
        if (diff > -30.0 && diff < 30.0)
            return diff;
    }
    return 0.0;
}

int64_t evo_audio_master_media_us(void *user)
{
    (void)user;
    if (audio_stream_index < 0 || audio_handle < 1 || audio_clock_seconds < 0.05)
        return -1;
    if (first_video_pts_seconds < 0.0)
        return -1;
    double base = first_video_pts_seconds + evo_av_audio_pts_offset_sec();
    int64_t us = (int64_t)(base * 1000000.0) +
                 (int64_t)(audio_clock_seconds * 1000000.0) +
                 ((int64_t)s_audio_delay_ms * 1000);
    return (us < 0) ? 0 : us;
}''')
    replace(pb, '''            audio_rel = audio_clock_seconds;
            /* #170: the audio delay moves the target, so video leads (or lags) audio on purpose. */
            behind = audio_rel + (double)s_audio_delay_ms / 1000.0 - video_rel; /* >0 => video late; <0 => video early */

            if (seek_discarding) {
                /* no pacing - the frame is about to be thrown away */
            } else if (audio_rel > 0.05 &&''', '''            audio_rel = audio_clock_seconds + evo_av_audio_pts_offset_sec();
            /* #170: the audio delay moves the target, so video leads (or lags) audio on purpose. */
            behind = audio_rel + (double)s_audio_delay_ms / 1000.0 - video_rel; /* >0 => video late; <0 => video early */

            if (seek_discarding) {
                /* no pacing - the frame is about to be thrown away */
            } else if (audio_clock_seconds > 0.05 &&''')
    replace(pb, '''                    usleep(sleep_us);
                    audio_rel = audio_clock_seconds;
                    behind = audio_rel + (double)s_audio_delay_ms / 1000.0 - video_rel;''',
        '''                    usleep(sleep_us);
                    audio_rel = audio_clock_seconds + evo_av_audio_pts_offset_sec();
                    behind = audio_rel + (double)s_audio_delay_ms / 1000.0 - video_rel;''')
    replace(app/'media/src/evo_audio_out.c',
        '''            if (video_rel >= EVO_AV_SYNC_SETTLE_SEC &&
                audio_clock_seconds + (double)evo_av_get_audio_delay_ms() / 1000.0 > video_rel + lead_max &&
                (*video_stuck_iters) < 125) {''',
        '''            if (video_rel >= EVO_AV_SYNC_SETTLE_SEC &&
                audio_clock_seconds + evo_av_audio_pts_offset_sec() +
                (double)evo_av_get_audio_delay_ms() / 1000.0 > video_rel + lead_max &&
                (*video_stuck_iters) < 125) {''')
    replace(app/'pp/include/pp_playback.h',
        'void pp_playback_notify_seek_begin(pp_playback *pb, int64_t target_pts_us);',
        'void pp_playback_notify_seek_begin(pp_playback *pb, int64_t target_pts_us);\nvoid pp_playback_rearm_seek_discard(pp_playback *pb, int64_t target_pts_us);')
    replace(app/'pp/src/pp_playback.c',
        '''void pp_playback_notify_seek_end(pp_playback *pb, int success,''',
        '''/* Re-arm the discard gate, keep a safe owned hold frame before decoder flush,
 * and clear stale pre-seek display PTS after both workers are parked so an
 * in-flight pre-seek frame on a backward seek cannot have cleared seek_discarding. */
void pp_playback_rearm_seek_discard(pp_playback *pb, int64_t target_pts_us)
{
    if (!pb)
        return;
    if (pb->lock)
        pthread_mutex_lock(mtx(pb));
    if (!pb->hold_valid)
        pb->hold_valid = hold_snapshot(pb);
    pb->display_pts_us = -1;
    pb->next_pts_us = -1;
    pb->prev_pts_us = -1;
    pb->seek_target_us = target_pts_us;
    pb->seek_discarding = 1;
    if (pb->lock)
        pthread_mutex_unlock(mtx(pb));
    pp_clock_pause(&pb->clock);
}

void pp_playback_notify_seek_end(pp_playback *pb, int success,''')
    replace(app/'media/src/evo_demux.c',
        '''    if (g_pp_pb.active) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }

    pthread_mutex_lock(
        &prospero_seek_mutex
    );''',
        '''    if (g_pp_pb.active && video_stream_index >= 0) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }

    pthread_mutex_lock(
        &prospero_seek_mutex
    );''')
    replace(app/'media/src/evo_demux.c',
        '''    if (g_pp_pb.active) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }

    /*
     * Wait for the video decode thread to be out of the decoder before''',
        '''    if (g_pp_pb.active && video_stream_index >= 0) {
        pp_playback_notify_seek_begin(
            &g_pp_pb,
            (int64_t)(target_seconds * 1000000.0)
        );
    }

    /*
     * Wait for the video decode thread to be out of the decoder before''')
    replace(app/'media/src/evo_demux.c',
        '''        evo_vdec_flush(g_vdec);   /* video codec + scratch frame/packet (A6) */''',
        '''        if (g_pp_pb.active && video_stream_index >= 0) {
            pp_playback_rearm_seek_discard(
                &g_pp_pb,
                (int64_t)(target_seconds * 1000000.0)
            );
        }

        evo_vdec_flush(g_vdec);   /* video codec + scratch frame/packet (A6) */''')


def patch_track_reopen(app):
    """Keep temporary decoder teardown inside the current browser session."""
    from polish import replace
    replace(app/'core/include/evo/screens/AudioTrackPickerScreen.hpp',
        '    void onExit() override;', '''    void onExit() override;
    // Main-thread ownership lasts until update/onExit joins the reopen worker.
    bool isSwitchingTracks() const { return m_threadLive; }''')
    replace(app/'core/src/Application.cpp',
        '''        IPlaybackController* pb = app.getPlaybackController();
        bool active = pb && pb->isActive();''',
        '''        IPlaybackController* pb = app.getPlaybackController();
        // An audio/quality reopen temporarily stops the decoder, not the session.
        // Do not read its changing clocks or reopen the browser until joined.
        if (auto* sm = app.getScreenManager()) {
            if (sm->getCurrentScreenId() == ScreenId::AudioTrackPicker &&
                static_cast<AudioTrackPickerScreen*>(sm->getCurrentScreen())->isSwitchingTracks())
                return;
        }
        bool active = pb && pb->isActive();''')


def patch_worker_start(app):
    """Unwind only successfully created workers when a partial start fails."""
    controller = app/'core/src/services/PlaybackController.cpp'
    text = controller.read_text()
    start = text.index('    // Start background worker threads')
    end = text.index('\n    m_playbackFsm.postEvent(PlaybackEvent::Play);', start)
    block = '''    // Running flags double as join ownership: never mark an uncreated worker.
    demux_thread_running = video_thread_running = 0;
    audio_decode_thread_running = audio_thread_running = 0;
'''
    for name, function, condition in (
        ('demux', 'demux_thread_func', 'true'),
        ('video', 'video_decode_thread_func', 'video_stream_index >= 0'),
        ('audio_decode', 'audio_decode_thread_func', 'audio_ctx != nullptr'),
        ('audio', 'audio_output_thread', 'audio_handle >= 1')):
        block += f'''    if ({condition}) {{
        {name}_thread_running = 1;
'''
        if name == 'video': block += '        video_thread_exited = 0;\n'
        block += f'''        const int rc = evo_thread_create(&{name}_thread, {function}, nullptr);
        evo_boot_log("playback worker start: kind={name} rc=%d", rc);
        if (rc != 0) {{
            {name}_thread_running = 0;
            stopPlayback();
            return false;
        }}
    }}
'''
    controller.write_text(text[:start] + block + text[end:])
