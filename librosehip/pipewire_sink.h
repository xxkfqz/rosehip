// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#pragma once

#define _GNU_SOURCE

#include <string.h>
#include <stdio.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>

#include "ringbuf.h"

typedef struct PipeWireSink
{
    struct pw_thread_loop *loop;
    struct pw_stream      *stream;
    RingBuffer            *ring;
    _Atomic bool           eof_notified;
    _Atomic int64_t        played_us;
    int                    rate;
    int                    channels;
    int                    bytes_per_frame;  // channels * bytes_per_sample
    enum spa_audio_format  format;
    void                 (*on_eof)(void *userdata);
    void                  *userdata;
} PipeWireSink;

[[nodiscard]] int   pw_sink_init(PipeWireSink *sink, RingBuffer *ring, int rate, int channels, enum spa_audio_format format, void (*on_eof)(void *userdata), void *userdata);
void                pw_sink_destroy(PipeWireSink *sink);

[[nodiscard]] int   pw_sink_start(PipeWireSink *sink);   // reset eof + activate
[[nodiscard]] int   pw_sink_pause(PipeWireSink *sink);   // deactivate
[[nodiscard]] int   pw_sink_resume(PipeWireSink *sink);  // activate (without reset eof)
void                pw_sink_stop(PipeWireSink *sink);    // deactivate

void                pw_sink_set_position(PipeWireSink *sink, int64_t position_us);
int64_t             pw_sink_get_position(const PipeWireSink *sink);
void                pw_sink_reset_eof(PipeWireSink *sink);
