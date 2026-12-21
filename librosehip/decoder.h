// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#pragma once

#define _GNU_SOURCE

#include <string.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <pthread.h>
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libswresample/swresample.h>
#include <libavutil/opt.h>
#include <libavutil/channel_layout.h>
#include <libavutil/mathematics.h>

#include "lib.h"
#include "ringbuf.h"

typedef void (*decoder_error_cb)(int errcode, void *userdata);

typedef struct Decoder
{
    // FFmpeg
    AVFormatContext *fmt_ctx;
    AVCodecContext  *codec_ctx;
    SwrContext      *swr_ctx;
    int              audio_stream_idx;

    // Source parameters
    int              src_rate;
    int              src_channels;
    enum AVSampleFormat src_fmt;

    // Output parameters (PipeWire)
    int              dst_rate;
    int              dst_channels;
    enum AVSampleFormat dst_fmt;

    // Control
    _Atomic bool     stop_flag;

    // Segment
    int64_t          segment_start_us;
    int64_t          segment_end_us;   // 0 = until the end
    int64_t          segment_duration_us;

    // Precise seek: skip frames with PTS < skip_until_us
    _Atomic int64_t  skip_until_us;

    // Position of the last decoded frame
    _Atomic int64_t  position_us;
    int64_t          duration_us;

    // Buffer
    RingBuffer      *ring;

    pthread_t        thread;
    bool             thread_started;

    decoder_error_cb error_cb;
    void            *error_userdata;
} Decoder;

int     decoder_open(Decoder *d, const char *path, RingBuffer *ring, int dst_rate, int dst_channels, enum AVSampleFormat dst_fmt);
void    decoder_close(Decoder *d);

int     decoder_start_thread(Decoder *d);
void    decoder_stop_thread(Decoder *d);

int     decoder_seek(Decoder *d, int64_t position_us);
void    decoder_abort(Decoder *d);

int64_t decoder_get_duration_us(const Decoder *d);
int64_t decoder_get_position_us(const Decoder *d);

void    decoder_set_segment(Decoder *d, int64_t start_us, int64_t duration_us);
