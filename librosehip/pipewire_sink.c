// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#include "pipewire_sink.h"

static void on_process(void *userdata)
{
    PipeWireSink *sink = userdata;
    struct pw_buffer *b = pw_stream_dequeue_buffer(sink->stream);
    if (!b)
        return;

    struct spa_buffer *buf = b->buffer;
    uint8_t *dst = buf->datas[0].data;
    if (!dst)
    {
        pw_stream_queue_buffer(sink->stream, b);
        return;
    }

    uint32_t stride = (uint32_t)sink->bytes_per_frame;
    uint32_t max_frames = buf->datas[0].maxsize / stride;
    if (b->requested)
        max_frames = SPA_MIN(max_frames, b->requested);
    uint32_t want = max_frames * stride;

    size_t got = rb_read(sink->ring, dst, want);

    if (got > 0)
    {
        buf->datas[0].chunk->offset = 0;
        buf->datas[0].chunk->stride = stride;
        buf->datas[0].chunk->size = got;
        if (got < want)
            memset(dst + got, 0, want - got);

        int64_t delta_us = (int64_t)got * 1000000LL / ((int64_t)sink->rate * sink->bytes_per_frame);
        atomic_fetch_add(&sink->played_us, delta_us);
    }
    else
    {
        memset(dst, 0, want);
        buf->datas[0].chunk->offset = 0;
        buf->datas[0].chunk->stride = stride;
        buf->datas[0].chunk->size = want;
    }

    pw_stream_queue_buffer(sink->stream, b);

    // Stream end - only on natural EOF and an empty buffer.
    if (rb_is_eof(sink->ring) && rb_available(sink->ring) == 0)
    {
        if (!atomic_exchange(&sink->eof_notified, true))
        {
            if (sink->on_eof)
                sink->on_eof(sink->userdata);
        }
    }
}

static const struct pw_stream_events stream_events =
{
    PW_VERSION_STREAM_EVENTS,
    .process = on_process,
};

static int bytes_per_sample(enum spa_audio_format f)
{
    switch (f)
    {
        case SPA_AUDIO_FORMAT_U8:
        case SPA_AUDIO_FORMAT_S8:
            return 1;
        case SPA_AUDIO_FORMAT_S16:
        case SPA_AUDIO_FORMAT_S16_BE:
            return 2;
        case SPA_AUDIO_FORMAT_S24_32:
        case SPA_AUDIO_FORMAT_S32:
        case SPA_AUDIO_FORMAT_S32_BE:
        case SPA_AUDIO_FORMAT_F32:
        case SPA_AUDIO_FORMAT_F32_BE:
            return 4;
        case SPA_AUDIO_FORMAT_F64:
        case SPA_AUDIO_FORMAT_F64_BE:
            return 8;
        default:
            return 4;
    }
}

int pw_sink_init(PipeWireSink *sink, RingBuffer *ring, int rate, int channels, enum spa_audio_format format, void (*on_eof)(void *userdata), void *userdata)
{
    memset(sink, 0, sizeof(*sink));
    sink->ring = ring;
    sink->rate = rate;
    sink->channels = channels;
    sink->bytes_per_frame = bytes_per_sample(format) * channels;
    sink->format = format;
    sink->on_eof = on_eof;
    sink->userdata = userdata;
    atomic_store(&sink->eof_notified, false);
    atomic_store(&sink->played_us, 0);

    int _argc = 1;
    char *_argv[] = {"Rosehip", NULL};
    char **_argv_ptr = _argv;
    pw_init(&_argc, &_argv_ptr);

    sink->loop = pw_thread_loop_new("rosehip", NULL);
    if (!sink->loop)
        return -1;

    pw_thread_loop_lock(sink->loop);

    sink->stream = pw_stream_new_simple(
        pw_thread_loop_get_loop(sink->loop),
        "rosehip",
        pw_properties_new(
            PW_KEY_MEDIA_TYPE,          "Audio",
            PW_KEY_MEDIA_CATEGORY,      "Playback",
            PW_KEY_MEDIA_ROLE,          "Music",
            PW_KEY_MEDIA_NAME,          "Rosehip",
            PW_KEY_APP_NAME,            "Rosehip",
            PW_KEY_APP_ICON_NAME,       "rosehip",
            PW_KEY_NODE_NAME,           "rosehip",
            PW_KEY_NODE_DESCRIPTION,    "Rosehip",
            NULL
        ),
        &stream_events,
        sink
    );

    if (!sink->stream)
    {
        pw_thread_loop_unlock(sink->loop);
        pw_thread_loop_destroy(sink->loop);
        sink->loop = NULL;
        return -1;
    }

    uint8_t buffer[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
    const struct spa_pod *params[1];
    params[0] = spa_format_audio_raw_build(
        &b,
        SPA_PARAM_EnumFormat,
        &SPA_AUDIO_INFO_RAW_INIT(
            .format = format,
            .channels = channels,
            .rate = rate
        )
    );

    int ret = pw_stream_connect(
        sink->stream,
        PW_DIRECTION_OUTPUT,
        PW_ID_ANY,
        PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_RT_PROCESS,
        params,
        1
    );

    if (ret >= 0)
    {
        // The thread loop is started once and lives until pw_sink_destroy;
        // the stream starts inactive - activation via set_active.
        ret = pw_thread_loop_start(sink->loop);
        pw_stream_set_active(sink->stream, false);
    }

    pw_thread_loop_unlock(sink->loop);

    if (ret < 0)
        return -1;
    return 0;
}

int pw_sink_start(PipeWireSink *sink)
{
    if (!sink || !sink->loop)
        return -1;

    atomic_store(&sink->eof_notified, false);
    pw_thread_loop_lock(sink->loop);
    pw_stream_set_active(sink->stream, true);
    pw_thread_loop_unlock(sink->loop);
    return 0;
}

int pw_sink_pause(PipeWireSink *sink)
{
    if (!sink || !sink->loop)
        return -1;

    pw_thread_loop_lock(sink->loop);
    pw_stream_set_active(sink->stream, false);
    pw_thread_loop_unlock(sink->loop);
    return 0;
}

int pw_sink_resume(PipeWireSink *sink)
{
    if (!sink || !sink->loop)
        return -1;

    pw_thread_loop_lock(sink->loop);
    pw_stream_set_active(sink->stream, true);
    pw_thread_loop_unlock(sink->loop);
    return 0;
}

void pw_sink_stop(PipeWireSink *sink)
{
    if (!sink || !sink->loop)
        return;

    pw_thread_loop_lock(sink->loop);
    pw_stream_set_active(sink->stream, false);
    pw_thread_loop_unlock(sink->loop);
}

void pw_sink_set_position(PipeWireSink *sink, int64_t position_us)
{
    if (!sink)
        return;
    atomic_store(&sink->played_us, position_us);
}

int64_t pw_sink_get_position(const PipeWireSink *sink)
{
    return sink ? atomic_load(&sink->played_us) : 0;
}

void pw_sink_reset_eof(PipeWireSink *sink)
{
    if (!sink)
        return;
    atomic_store(&sink->eof_notified, false);
}

void pw_sink_destroy(PipeWireSink *sink)
{
    if (!sink || !sink->loop)
    {
        pw_deinit();
        return;
    }

    // Stop the stream before destroying it. By this point the caller
    // code should already have called rb_abort to wake on_process
    // from rb_read (see ap_stop).
    pw_thread_loop_stop(sink->loop);

    pw_thread_loop_lock(sink->loop);
    if (sink->stream)
    {
        pw_stream_set_active(sink->stream, false);
        pw_stream_destroy(sink->stream);
        sink->stream = NULL;
    }
    pw_thread_loop_unlock(sink->loop);
    pw_thread_loop_destroy(sink->loop);
    sink->loop = NULL;

    pw_deinit();
}
