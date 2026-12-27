// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#pragma once

#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <pthread.h>

typedef struct RingBuffer
{
    uint8_t *data;
    size_t capacity;
    size_t stride;
    _Atomic size_t write_pos;
    _Atomic size_t read_pos;
    _Atomic bool eof;
    _Atomic bool aborted;
    pthread_mutex_t mtx;
    pthread_cond_t  cond_space;
    pthread_cond_t  cond_data;
} RingBuffer;

[[nodiscard]] int  rb_init(RingBuffer *rb, size_t capacity, size_t stride);
void               rb_destroy(RingBuffer *rb);
void               rb_reset(RingBuffer *rb);

[[nodiscard]] int  rb_write(RingBuffer *rb, const uint8_t *src, size_t len);
size_t             rb_read(RingBuffer *rb, uint8_t *dst, size_t len);
size_t             rb_available(const RingBuffer *rb);

void               rb_set_eof(RingBuffer *rb);
bool               rb_is_eof(const RingBuffer *rb);
void               rb_abort(RingBuffer *rb);
void               rb_clear_abort(RingBuffer *rb);
bool               rb_is_aborted(const RingBuffer *rb);
