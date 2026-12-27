// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#include "ringbuf.h"

int rb_init(RingBuffer *rb, size_t capacity, size_t stride)
{
    memset(rb, 0, sizeof(*rb));
    rb->data = malloc(capacity);
    if (!rb->data)
        return -1;
    rb->capacity = capacity;
    rb->stride = stride > 0 ? stride : 1;

    atomic_store(&rb->write_pos, 0);
    atomic_store(&rb->read_pos, 0);
    atomic_store(&rb->eof, false);
    atomic_store(&rb->aborted, false);

    pthread_mutex_init(&rb->mtx, NULL);
    pthread_cond_init(&rb->cond_space, NULL);
    pthread_cond_init(&rb->cond_data, NULL);

    return 0;
}

void rb_destroy(RingBuffer *rb)
{
    if (!rb || !rb->data)
        return;

    pthread_mutex_destroy(&rb->mtx);
    pthread_cond_destroy(&rb->cond_space);
    pthread_cond_destroy(&rb->cond_data);
    free(rb->data);
    rb->data = NULL;
}

void rb_reset(RingBuffer *rb)
{
    if (!rb || !rb->data)
        return;

    pthread_mutex_lock(&rb->mtx);
    atomic_store(&rb->write_pos, 0);
    atomic_store(&rb->read_pos, 0);
    atomic_store(&rb->eof, false);
    atomic_store(&rb->aborted, false);
    pthread_cond_broadcast(&rb->cond_space);
    pthread_cond_broadcast(&rb->cond_data);
    pthread_mutex_unlock(&rb->mtx);
}

static size_t rb_used(const RingBuffer *rb)
{
    size_t w = atomic_load(&rb->write_pos);
    size_t r = atomic_load(&rb->read_pos);
    return (w >= r) ? (w - r) : (rb->capacity - r + w);
}

size_t rb_available(const RingBuffer *rb)
{
    if (!rb || !rb->data)
        return 0;
    return rb_used(rb);
}

size_t rb_read(RingBuffer *rb, uint8_t *dst, size_t len)
{
    if (!rb || !rb->data)
        return 0;

    pthread_mutex_lock(&rb->mtx);
    while (rb_used(rb) == 0 && !atomic_load(&rb->eof) && !atomic_load(&rb->aborted))
        pthread_cond_wait(&rb->cond_data, &rb->mtx);

    size_t avail = rb_used(rb);
    size_t n = (len < avail) ? len : avail;
    size_t r = atomic_load(&rb->read_pos);
    size_t first = rb->capacity - r;
    if (first > n)
        first = n;

    memcpy(dst, rb->data + r, first);
    if (n > first)
        memcpy(dst + first, rb->data, n - first);

    atomic_store(&rb->read_pos, (r + n) % rb->capacity);
    pthread_cond_signal(&rb->cond_space);
    pthread_mutex_unlock(&rb->mtx);

    return n;
}

int rb_write(RingBuffer *rb, const uint8_t *src, size_t len)
{
    if (!rb || !rb->data)
        return -1;

    pthread_mutex_lock(&rb->mtx);
    size_t written = 0;
    while (written < len)
    {
        if (atomic_load(&rb->aborted))
            break;

        size_t free_space = rb->capacity - rb_used(rb) - 1;
        size_t chunk = len - written;
        if (chunk > free_space)
            chunk = free_space;

        if (rb->stride > 1)
            chunk -= chunk % rb->stride;

        if (chunk == 0)
        {
            pthread_cond_wait(&rb->cond_space, &rb->mtx);
            continue;
        }

        size_t w = atomic_load(&rb->write_pos);
        size_t first = rb->capacity - w;
        if (first > chunk)
            first = chunk;

        memcpy(rb->data + w, src + written, first);
        if (chunk > first)
            memcpy(rb->data, src + written + first, chunk - first);

        atomic_store(&rb->write_pos, (w + chunk) % rb->capacity);
        written += chunk;
        pthread_cond_signal(&rb->cond_data);
    }

    pthread_mutex_unlock(&rb->mtx);
    return (written == len) ? 0 : -1;
}

void rb_set_eof(RingBuffer *rb)
{
    if (!rb || !rb->data)
        return;

    atomic_store(&rb->eof, true);
    pthread_cond_broadcast(&rb->cond_data);
}

bool rb_is_eof(const RingBuffer *rb)
{
    return rb && rb->data && atomic_load(&rb->eof);
}

void rb_abort(RingBuffer *rb)
{
    if (!rb || !rb->data)
        return;

    atomic_store(&rb->aborted, true);
    pthread_cond_broadcast(&rb->cond_space);
    pthread_cond_broadcast(&rb->cond_data);
}

void rb_clear_abort(RingBuffer *rb)
{
    if (!rb || !rb->data)
        return;

    pthread_mutex_lock(&rb->mtx);
    atomic_store(&rb->aborted, false);
    pthread_mutex_unlock(&rb->mtx);
}

bool rb_is_aborted(const RingBuffer *rb)
{
    return rb && rb->data && atomic_load(&rb->aborted);
}
