// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#pragma once

#define _GNU_SOURCE

#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <stdatomic.h>
#include <pthread.h>

#include "decoder.h"
#include "pipewire_sink.h"
#include "ringbuf.h"

typedef struct AudioPlayer AudioPlayer;

enum AudioPlayerError
{
    AP_OK                    =  0,
    AP_ERR_INVALID_ARG       = -1,
    AP_ERR_FFMPEG            = -2,
    AP_ERR_PIPEWIRE          = -3,
    AP_ERR_NO_MEMORY         = -4,
    AP_ERR_INVALID_STATE     = -5,
    AP_ERR_THREAD            = -6,
    AP_ERR_UNSUPPORTED_FMT   = -7,
};

enum AudioPlayerSignal
{
    AP_SIGNAL_END_OF_STREAM  = 1,
    AP_SIGNAL_ERROR          = 2,
};

typedef void (*ap_signal_cb)(int signal, int signal_data, void *userdata);

AudioPlayer    *ap_create(void);
void            ap_destroy(AudioPlayer *ap);

int             ap_open(AudioPlayer *ap, const char *filepath);
int             ap_close(AudioPlayer *ap);

int             ap_play(AudioPlayer *ap);
int             ap_pause(AudioPlayer *ap);
int             ap_stop(AudioPlayer *ap);

int             ap_play_segment(AudioPlayer *ap, int64_t start_us, int64_t duration_us);

int             ap_get_duration_us(const AudioPlayer *ap, int64_t *duration_us);
int             ap_get_position_us(const AudioPlayer *ap, int64_t *position_us);

int             ap_seek(AudioPlayer *ap, int64_t position_us);

void            ap_set_signal_callback(AudioPlayer *ap, ap_signal_cb cb, void *userdata);

const char     *ap_get_last_error(const AudioPlayer *ap);

bool            ap_is_playing(const AudioPlayer *ap);
