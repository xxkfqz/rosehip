// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#include "lib.h"

// 8 MiB - ~21 seconds at 48kHz stereo F32 (384 KB/s)
#define RING_CAPACITY (8u << 20)
#define PW_RATE       48000
#define PW_CHANNELS   2
#define PW_FORMAT     SPA_AUDIO_FORMAT_F32

struct AudioPlayer
{
    Decoder       decoder;
    PipeWireSink  sink;
    RingBuffer    ring;

    _Atomic int   state;          // 0=stopped, 1=playing, 2=paused
    _Atomic bool  needs_rewind;   // after EOF: the next play() rewinds to segment_start

    ap_signal_cb  signal_cb;
    void         *signal_userdata;
    char          last_error[256];

    pthread_mutex_t mtx;
    bool            opened;
    bool            pw_initialized;
};

static void set_error(AudioPlayer *ap, const char *msg)
{
    pthread_mutex_lock(&ap->mtx);
    snprintf(ap->last_error, sizeof(ap->last_error), "%s", msg);
    pthread_mutex_unlock(&ap->mtx);
}

static void notify_signal(AudioPlayer *ap, int sig, int data)
{
    if (ap->signal_cb)
        ap->signal_cb(sig, data, ap->signal_userdata);
}

static void on_pw_eof(void *userdata)
{
    AudioPlayer *ap = userdata;
    atomic_store(&ap->needs_rewind, true);
    atomic_store(&ap->state, 0);
    notify_signal(ap, AP_SIGNAL_END_OF_STREAM, 0);
}

static void on_decoder_error(int errcode, void *userdata)
{
    AudioPlayer *ap = userdata;
    set_error(ap, "decoder error");
    notify_signal(ap, AP_SIGNAL_ERROR, errcode);
}

AudioPlayer *ap_create(void)
{
    AudioPlayer *ap = calloc(1, sizeof(*ap));
    if (!ap)
        return NULL;

    pthread_mutex_init(&ap->mtx, NULL);
    atomic_store(&ap->state, 0);
    atomic_store(&ap->needs_rewind, false);
    return ap;
}

void ap_destroy(AudioPlayer *ap)
{
    if (!ap)
        return;

    ap_stop(ap);
    if (ap->pw_initialized)
    {
        pw_sink_destroy(&ap->sink);
        ap->pw_initialized = false;
    }

    if (ap->opened)
    {
        decoder_close(&ap->decoder);
        ap->opened = false;
    }

    rb_destroy(&ap->ring);
    pthread_mutex_destroy(&ap->mtx);
    free(ap);
}

int ap_open(AudioPlayer *ap, const char *filepath)
{
    if (!ap || !filepath)
        return AP_ERR_INVALID_ARG;

    if (ap->opened)
        ap_close(ap);

    if (rb_init(&ap->ring, RING_CAPACITY, PW_CHANNELS * sizeof(float)) < 0)
    {
        set_error(ap, "rb_init failed");
        return AP_ERR_NO_MEMORY;
    }

    int ret = decoder_open(&ap->decoder, filepath, &ap->ring,
                           PW_RATE, PW_CHANNELS, AV_SAMPLE_FMT_FLT);
    if (ret < 0)
    {
        set_error(ap, "decoder_open failed");
        rb_destroy(&ap->ring);
        return ret;
    }

    ap->decoder.error_cb = on_decoder_error;
    ap->decoder.error_userdata = ap;
    ap->opened = true;

    ret = pw_sink_init(&ap->sink, &ap->ring,
                       PW_RATE, PW_CHANNELS, PW_FORMAT,
                       on_pw_eof, ap);
    if (ret < 0)
    {
        set_error(ap, "pw_sink_init failed");
        decoder_close(&ap->decoder);
        ap->opened = false;
        rb_destroy(&ap->ring);
        return AP_ERR_PIPEWIRE;
    }
    ap->pw_initialized = true;

    atomic_store(&ap->state, 0);
    atomic_store(&ap->needs_rewind, false);

    return AP_OK;
}

int ap_close(AudioPlayer *ap)
{
    if (!ap || !ap->opened)
        return AP_ERR_INVALID_STATE;

    ap_stop(ap);
    if (ap->pw_initialized)
    {
        pw_sink_destroy(&ap->sink);
        ap->pw_initialized = false;
    }

    decoder_close(&ap->decoder);
    ap->opened = false;
    rb_destroy(&ap->ring);

    return AP_OK;
}

int ap_play(AudioPlayer *ap)
{
    if (!ap || !ap->opened)
        return AP_ERR_INVALID_STATE;

    int state = atomic_load(&ap->state);
    if (state == 1)
        return AP_OK;

    if (state == 2)
    {
        // Resuming after pause. The decoder was stopped in ap_pause;
        // the buffer is preserved, so it is not reset.
        rb_clear_abort(&ap->ring);
        int ret = decoder_start_thread(&ap->decoder);
        if (ret < 0)
        {
            set_error(ap, "decoder_start_thread failed");
            return ret;
        }
        ret = pw_sink_resume(&ap->sink);
        if (ret < 0)
        {
            decoder_stop_thread(&ap->decoder);
            set_error(ap, "pw_sink_resume failed");
            return AP_ERR_PIPEWIRE;
        }
        atomic_store(&ap->state, 1);

        return AP_OK;
    }

    // state == 0: fresh start
    if (atomic_exchange(&ap->needs_rewind, false))
    {
        int64_t rewind_pos = ap->decoder.segment_start_us;
        int ret = decoder_seek(&ap->decoder, rewind_pos);
        if (ret < 0)
        {
            set_error(ap, "rewind seek failed");
            return ret;
        }
        rb_reset(&ap->ring);
        pw_sink_set_position(&ap->sink, rewind_pos);
    }

    int ret = decoder_start_thread(&ap->decoder);
    if (ret < 0)
    {
        set_error(ap, "decoder_start_thread failed");
        return ret;
    }

    ret = pw_sink_start(&ap->sink);
    if (ret < 0)
    {
        decoder_stop_thread(&ap->decoder);
        set_error(ap, "pw_sink_start failed");
        return AP_ERR_PIPEWIRE;
    }

    atomic_store(&ap->state, 1);
    return AP_OK;
}

int ap_play_segment(AudioPlayer *ap, int64_t start_us, int64_t duration_us)
{
    if (!ap || !ap->opened)
        return AP_ERR_INVALID_STATE;

    if (start_us < 0 || duration_us < 0)
        return AP_ERR_INVALID_ARG;

    ap_stop(ap);

    decoder_set_segment(&ap->decoder, start_us, duration_us);
    int ret = decoder_seek(&ap->decoder, start_us);
    if (ret < 0)
    {
        set_error(ap, "decoder_seek (segment) failed");
        return ret;
    }
    rb_reset(&ap->ring);
    pw_sink_set_position(&ap->sink, start_us);
    pw_sink_reset_eof(&ap->sink);

    ret = decoder_start_thread(&ap->decoder);
    if (ret < 0)
        return ret;

    ret = pw_sink_start(&ap->sink);
    if (ret < 0)
    {
        decoder_stop_thread(&ap->decoder);
        return AP_ERR_PIPEWIRE;
    }

    atomic_store(&ap->state, 1);
    return AP_OK;
}

int ap_pause(AudioPlayer *ap)
{
    if (!ap || atomic_load(&ap->state) != 1)
        return AP_ERR_INVALID_STATE;

    // Stop audio immediately - deactivate the PipeWire RT callbacks.
    int ret = pw_sink_pause(&ap->sink);
    if (ret < 0)
        return AP_ERR_PIPEWIRE;

    // Stop the decoder. The buffer is preserved intact - on resume,
    // playback continues from exactly the same place.
    decoder_abort(&ap->decoder);
    decoder_stop_thread(&ap->decoder);

    atomic_store(&ap->state, 2);
    return AP_OK;
}

int ap_stop(AudioPlayer *ap)
{
    if (!ap)
        return AP_ERR_INVALID_ARG;

    if (ap->ring.data)
        rb_abort(&ap->ring);
    decoder_stop_thread(&ap->decoder);
    pw_sink_stop(&ap->sink);

    if (ap->opened)
    {
        // Return to the beginning (in the context of the segment -
        // to segment_start).
        decoder_seek(&ap->decoder, 0);
        decoder_set_segment(&ap->decoder, 0, 0);
    }

    rb_reset(&ap->ring);
    pw_sink_set_position(&ap->sink, 0);
    pw_sink_reset_eof(&ap->sink);
    atomic_store(&ap->needs_rewind, false);
    atomic_store(&ap->state, 0);
    return AP_OK;
}

int ap_get_duration_us(const AudioPlayer *ap, int64_t *duration_us)
{
    if (!ap || !ap->opened || !duration_us)
        return AP_ERR_INVALID_ARG;

    *duration_us = decoder_get_duration_us(&ap->decoder);
    return AP_OK;
}

int ap_get_position_us(const AudioPlayer *ap, int64_t *position_us)
{
    if (!ap || !ap->opened || !position_us)
        return AP_ERR_INVALID_ARG;

    *position_us = pw_sink_get_position(&ap->sink);
    return AP_OK;
}

int ap_seek(AudioPlayer *ap, int64_t position_us)
{
    if (!ap || !ap->opened)
        return AP_ERR_INVALID_STATE;
    if (position_us < 0)
        return AP_ERR_INVALID_ARG;

    int state = atomic_load(&ap->state);

    // CRITICAL: stop the decoder BEFORE seek, otherwise there is a race
    // on fmt_ctx/codec_ctx/swr_ctx between our seek and the decoder
    // thread -> SIGSEGV.
    if (ap->decoder.thread_started)
    {
        decoder_abort(&ap->decoder);
        decoder_stop_thread(&ap->decoder);
    }

    int ret = decoder_seek(&ap->decoder, position_us);
    if (ret < 0)
    {
        set_error(ap, "decoder_seek failed");
        // Try to recover playback if it was active.
        if (state == 1) decoder_start_thread(&ap->decoder);
        return ret;
    }

    rb_reset(&ap->ring);
    pw_sink_set_position(&ap->sink, position_us);
    pw_sink_reset_eof(&ap->sink);

    if (state == 1)
    {
        ret = decoder_start_thread(&ap->decoder);
        if (ret < 0)
        {
            set_error(ap, "decoder_start_thread failed");
            return ret;
        }
    }

    // state == 2 (paused): the decoder stays stopped until ap_play.
    return AP_OK;
}

void ap_set_signal_callback(AudioPlayer *ap, ap_signal_cb cb, void *userdata)
{
    if (!ap)
        return;

    ap->signal_cb = cb;
    ap->signal_userdata = userdata;
}

const char *ap_get_last_error(const AudioPlayer *ap)
{
    return ap ? ap->last_error : "null player";
}

bool ap_is_playing(const AudioPlayer *ap)
{
    return ap && atomic_load(&ap->state) == 1;
}
