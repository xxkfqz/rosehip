// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: 2026 xxkfqz

#include "decoder.h"

static int init_swr(Decoder *d)
{
    AVChannelLayout src_layout, dst_layout;
    av_channel_layout_default(&src_layout, d->src_channels);
    av_channel_layout_default(&dst_layout, d->dst_channels);

    int ret = swr_alloc_set_opts2(
        &d->swr_ctx,
        &dst_layout, d->dst_fmt, d->dst_rate,
        &src_layout, d->src_fmt, d->src_rate,
        0,
        NULL
    );
    if (ret < 0)
        return AP_ERR_FFMPEG;

    if (swr_init(d->swr_ctx) < 0)
    {
        swr_free(&d->swr_ctx);
        return AP_ERR_FFMPEG;
    }

    return 0;
}

int decoder_open(Decoder *d, const char *path, RingBuffer *ring,
                 int dst_rate, int dst_channels, enum AVSampleFormat dst_fmt)
{
    memset(d, 0, sizeof(*d));
    d->ring = ring;
    d->dst_rate = dst_rate;
    d->dst_channels = dst_channels;
    d->dst_fmt = dst_fmt;

    if (avformat_open_input(&d->fmt_ctx, path, NULL, NULL) < 0)
        return AP_ERR_FFMPEG;

    if (avformat_find_stream_info(d->fmt_ctx, NULL) < 0)
    {
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_FFMPEG;
    }

    d->audio_stream_idx = av_find_best_stream(d->fmt_ctx, AVMEDIA_TYPE_AUDIO, -1, -1, NULL, 0);
    if (d->audio_stream_idx < 0)
    {
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_FFMPEG;
    }

    AVStream *st = d->fmt_ctx->streams[d->audio_stream_idx];
    const AVCodec *codec = avcodec_find_decoder(st->codecpar->codec_id);
    if (!codec)
    {
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_UNSUPPORTED_FMT;
    }

    d->codec_ctx = avcodec_alloc_context3(codec);
    if (!d->codec_ctx)
    {
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_NO_MEMORY;
    }

    if (avcodec_parameters_to_context(d->codec_ctx, st->codecpar) < 0)
    {
        avcodec_free_context(&d->codec_ctx);
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_FFMPEG;
    }

    if (avcodec_open2(d->codec_ctx, codec, NULL) < 0)
    {
        avcodec_free_context(&d->codec_ctx);
        avformat_close_input(&d->fmt_ctx);
        return AP_ERR_FFMPEG;
    }

    d->src_rate     = d->codec_ctx->sample_rate;
    d->src_channels = d->codec_ctx->ch_layout.nb_channels;
    d->src_fmt      = d->codec_ctx->sample_fmt;

    if (d->fmt_ctx->duration != AV_NOPTS_VALUE)
        d->duration_us = d->fmt_ctx->duration * 1000000LL / AV_TIME_BASE;
    else
    {
        if (st->duration != AV_NOPTS_VALUE)
            d->duration_us = av_rescale_q(st->duration, st->time_base, AV_TIME_BASE_Q);
        else
            d->duration_us = 0;
    }

    int ret = init_swr(d);
    if (ret < 0)
    {
        avcodec_free_context(&d->codec_ctx);
        avformat_close_input(&d->fmt_ctx);
        return ret;
    }

    return AP_OK;
}

void decoder_close(Decoder *d)
{
    if (!d)
        return;

    if (d->swr_ctx)
        swr_free(&d->swr_ctx);

    if (d->codec_ctx)
        avcodec_free_context(&d->codec_ctx);

    if (d->fmt_ctx)
        avformat_close_input(&d->fmt_ctx);
}

int decoder_seek(Decoder *d, int64_t position_us)
{
    if (!d->fmt_ctx || !d->codec_ctx || !d->swr_ctx)
        return AP_ERR_INVALID_STATE;

    AVStream *st = d->fmt_ctx->streams[d->audio_stream_idx];
    int64_t ts = av_rescale_q(position_us, AV_TIME_BASE_Q, st->time_base);

    int ret = av_seek_frame(d->fmt_ctx, d->audio_stream_idx, ts, AVSEEK_FLAG_BACKWARD);
    if (ret < 0)
        return AP_ERR_FFMPEG;

    avcodec_flush_buffers(d->codec_ctx);
    swr_close(d->swr_ctx);
    swr_init(d->swr_ctx);

    atomic_store(&d->position_us, position_us);
    atomic_store(&d->skip_until_us, position_us);
    return AP_OK;
}

void decoder_set_segment(Decoder *d, int64_t start_us, int64_t duration_us)
{
    d->segment_start_us = start_us;
    d->segment_end_us = (duration_us > 0) ? (start_us + duration_us) : 0;
    d->segment_duration_us = duration_us;
    atomic_store(&d->skip_until_us, start_us);
}

// Processes a single decoded frame: resample + write to the buffer.
// Returns: 0 - success, 1 - end of segment, <0 - error.
static int process_frame(Decoder *d, AVFrame *frame)
{
    AVStream *st = d->fmt_ctx->streams[d->audio_stream_idx];

    int64_t pts_us = 0;
    if (frame->pts != AV_NOPTS_VALUE)
        pts_us = av_rescale_q(frame->pts, st->time_base, AV_TIME_BASE_Q);
    else
        pts_us = atomic_load(&d->position_us);

    int64_t skip = atomic_load(&d->skip_until_us);
    if (skip > 0 && pts_us < skip)
        return 0;

    if (d->segment_end_us > 0 && pts_us >= d->segment_end_us)
        return 1;

    int max_out = swr_get_out_samples(d->swr_ctx, frame->nb_samples);
    uint8_t *out_buf = NULL;
    int out_linesize = 0;
    int ret = av_samples_alloc(&out_buf, &out_linesize, d->dst_channels, max_out, d->dst_fmt, 0);
    if (ret < 0)
        return AP_ERR_NO_MEMORY;

    int out_samples = swr_convert(
        d->swr_ctx,
        &out_buf,
        max_out,
        (const uint8_t **)frame->extended_data,
        frame->nb_samples
    );
    if (out_samples < 0)
    {
        av_freep(&out_buf);
        return AP_ERR_FFMPEG;
    }

    int buf_size = av_samples_get_buffer_size(
        NULL,
        d->dst_channels,
        out_samples,
        d->dst_fmt,
        1
    );
    if (buf_size > 0)
    {
        if (rb_write(d->ring, out_buf, buf_size) < 0)
        {
            av_freep(&out_buf);
            return -1;
        }
    }
    av_freep(&out_buf);

    atomic_store(&d->position_us, pts_us);
    return 0;
}

static int decode_and_resample(Decoder *d, AVFrame *frame, AVPacket *pkt)
{
    int ret = avcodec_send_packet(d->codec_ctx, pkt);
    if (ret < 0 && ret != AVERROR(EAGAIN) && ret != AVERROR_EOF)
        return AP_ERR_FFMPEG;

    while (true)
    {
        ret = avcodec_receive_frame(d->codec_ctx, frame);
        if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF)
            break;

        if (ret < 0)
        {
            av_frame_unref(frame);
            return AP_ERR_FFMPEG;
        }

        int r = process_frame(d, frame);
        av_frame_unref(frame);

        if (r != 0)
            return r;
    }
    return 0;
}

static void *decoder_thread_func(void *arg)
{
    Decoder *d = arg;
    AVFrame *frame = av_frame_alloc();
    AVPacket *pkt = av_packet_alloc();
    if (!frame || !pkt)
    {
        if (frame)
            av_frame_free(&frame);
        if (pkt)
            av_packet_free(&pkt);

        return NULL;
    }

    while (!atomic_load(&d->stop_flag))
    {
        int ret = av_read_frame(d->fmt_ctx, pkt);

        if (ret == AVERROR_EOF)
        {
            // flush: process the remaining frames from the decoder.
            avcodec_send_packet(d->codec_ctx, NULL);
            while (true)
            {
                int fr = avcodec_receive_frame(d->codec_ctx, frame);
                if (fr == AVERROR_EOF || fr == AVERROR(EAGAIN))
                    break;
                if (fr < 0)
                    break;

                process_frame(d, frame);
                av_frame_unref(frame);
            }
            rb_set_eof(d->ring);
            break;
        }

        if (ret < 0)
        {
            if (!atomic_load(&d->stop_flag))
            {
                if (d->error_cb)
                    d->error_cb(AP_ERR_FFMPEG, d->error_userdata);
                rb_set_eof(d->ring);
            }
            break;
        }

        if (pkt->stream_index != d->audio_stream_idx)
        {
            av_packet_unref(pkt);
            continue;
        }

        int r = decode_and_resample(d, frame, pkt);
        av_packet_unref(pkt);

        if (r == 1)           // end of segment
        {
            rb_set_eof(d->ring);
            break;
        }
        if (r < 0)
        {
            // if this is an abort (stop/seek/pause), do not notify an error.
            if (!atomic_load(&d->stop_flag))
            {
                if (d->error_cb)
                    d->error_cb(r, d->error_userdata);
                rb_set_eof(d->ring);
            }
            break;
        }
    }

    av_frame_free(&frame);
    av_packet_free(&pkt);
    return NULL;
}

int decoder_start_thread(Decoder *d)
{
    if (d->thread_started)
        return AP_ERR_INVALID_STATE;

    atomic_store(&d->stop_flag, false);
    if (pthread_create(&d->thread, NULL, decoder_thread_func, d) != 0)
        return AP_ERR_THREAD;

    d->thread_started = true;
    return AP_OK;
}

void decoder_stop_thread(Decoder *d)
{
    if (!d->thread_started)
        return;

    atomic_store(&d->stop_flag, true);
    rb_abort(d->ring);
    pthread_join(d->thread, NULL);
    d->thread_started = false;
}

void decoder_abort(Decoder *d)
{
    atomic_store(&d->stop_flag, true);
    rb_abort(d->ring);
}

int64_t decoder_get_duration_us(const Decoder *d)
{
    return d->duration_us;
}
int64_t decoder_get_position_us(const Decoder *d)
{
    return atomic_load(&d->position_us);
}
