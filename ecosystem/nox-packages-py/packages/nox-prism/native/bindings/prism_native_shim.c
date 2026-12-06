#include "../include/prism_native_abi.h"

#include <limits.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(PRISM_HAVE_JPEG) && PRISM_HAVE_JPEG
#include <jpeglib.h>
#endif

#if defined(PRISM_HAVE_WEBP) && PRISM_HAVE_WEBP
#include <webp/decode.h>
#include <webp/encode.h>
#endif

#if defined(PRISM_HAVE_TIFF) && PRISM_HAVE_TIFF
#include <tiffio.h>
#endif

static void prism_set_error(PrismNativeError *out_err, PrismNativeStatus status, const char *msg) {
    if (!out_err) {
        return;
    }
    out_err->status = status;
    if (msg) {
        size_t n = strlen(msg);
        if (n >= sizeof(out_err->message)) {
            n = sizeof(out_err->message) - 1;
        }
        memcpy(out_err->message, msg, n);
        out_err->message[n] = '\0';
    } else {
        out_err->message[0] = '\0';
    }
}

static void prism_clear_error(PrismNativeError *out_err) {
    if (!out_err) {
        return;
    }
    out_err->status = PRISM_NATIVE_OK;
    out_err->message[0] = '\0';
}

static void prism_libc_free(uint8_t *p) {
    free(p);
}

static int prism_validate_dims(
    uint32_t width,
    uint32_t height,
    uint8_t channels,
    const PrismNativeLimits *limits,
    size_t *out_bytes,
    PrismNativeError *out_err
) {
    if (width == 0 || height == 0 || (channels != 1 && channels != 3 && channels != 4)) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "invalid dimensions or channel count");
        return 0;
    }
    if (limits) {
        if (limits->max_width > 0 && width > limits->max_width) {
            prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "width exceeds max_width");
            return 0;
        }
        if (limits->max_height > 0 && height > limits->max_height) {
            prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "height exceeds max_height");
            return 0;
        }
    }

    uint64_t pixels = (uint64_t)width * (uint64_t)height;
    if (limits && limits->max_pixels > 0 && pixels > limits->max_pixels) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "pixel count exceeds max_pixels");
        return 0;
    }
    if (pixels > (uint64_t)SIZE_MAX / (uint64_t)channels) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "decoded byte size overflow");
        return 0;
    }
    uint64_t bytes = pixels * (uint64_t)channels;
    if (limits && limits->max_decoded_bytes > 0 && bytes > limits->max_decoded_bytes) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "decoded bytes exceed max_decoded_bytes");
        return 0;
    }
    if (out_bytes) {
        *out_bytes = (size_t)bytes;
    }
    return 1;
}

static int prism_validate_encode_input(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    const PrismNativeLimits *limits,
    PrismNativeError *out_err
) {
    if (!pixels) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "pixels pointer is null");
        return 0;
    }
    if (!prism_validate_dims(width, height, channels, limits, NULL, out_err)) {
        return 0;
    }
    uint64_t min_row = (uint64_t)width * (uint64_t)channels;
    uint32_t eff_stride = stride == 0 ? (uint32_t)min_row : stride;
    if ((uint64_t)eff_stride < min_row) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "stride smaller than width * channels");
        return 0;
    }
    uint64_t required = (uint64_t)(height - 1) * (uint64_t)eff_stride + min_row;
    if (required > (uint64_t)pixels_len) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "pixels buffer smaller than required stride * height");
        return 0;
    }
    return 1;
}

uint32_t prism_native_abi_version(void) {
    return PRISM_NATIVE_ABI_VERSION;
}

void prism_native_free_buffer(PrismNativeBuffer *buf) {
    if (!buf) {
        return;
    }
    if (buf->data && buf->free_fn) {
        buf->free_fn(buf->data);
    }
    memset(buf, 0, sizeof(*buf));
}

/* ============================================================================
 * JPEG (libjpeg / libjpeg-turbo)
 * ========================================================================== */

#if defined(PRISM_HAVE_JPEG) && PRISM_HAVE_JPEG

typedef struct PrismJpegErrorMgr {
    struct jpeg_error_mgr pub;
    jmp_buf setjmp_buf;
    char msg[JMSG_LENGTH_MAX];
} PrismJpegErrorMgr;

static void prism_jpeg_error_exit(j_common_ptr cinfo) {
    PrismJpegErrorMgr *err = (PrismJpegErrorMgr *)cinfo->err;
    (*cinfo->err->format_message)(cinfo, err->msg);
    longjmp(err->setjmp_buf, 1);
}

static void prism_jpeg_emit_message(j_common_ptr cinfo, int msg_level) {
    (void)cinfo;
    (void)msg_level;
}

PrismNativeStatus prism_native_jpeg_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    uint8_t strip_private_metadata,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)strip_private_metadata;
    prism_clear_error(out_err);
    if (!out_buf || !input || input_len == 0) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "invalid JPEG decode arguments");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    struct jpeg_decompress_struct cinfo;
    PrismJpegErrorMgr jerr;
    uint8_t *raw = NULL;

    cinfo.err = jpeg_std_error(&jerr.pub);
    jerr.pub.error_exit = prism_jpeg_error_exit;
    jerr.pub.emit_message = prism_jpeg_emit_message;
    jerr.msg[0] = '\0';

    if (setjmp(jerr.setjmp_buf)) {
        free(raw);
        jpeg_destroy_decompress(&cinfo);
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, jerr.msg[0] ? jerr.msg : "libjpeg decode error");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    jpeg_create_decompress(&cinfo);
    jpeg_mem_src(&cinfo, input, (unsigned long)input_len);
    if (jpeg_read_header(&cinfo, TRUE) != JPEG_HEADER_OK) {
        jpeg_destroy_decompress(&cinfo);
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "invalid JPEG header");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    cinfo.out_color_space = JCS_RGB;
    jpeg_calc_output_dimensions(&cinfo);

    size_t total_bytes = 0;
    if (!prism_validate_dims(cinfo.output_width, cinfo.output_height, 3, limits, &total_bytes, out_err)) {
        PrismNativeStatus st = out_err ? out_err->status : PRISM_NATIVE_ERR_RESOURCE_LIMIT;
        jpeg_destroy_decompress(&cinfo);
        return st;
    }

    raw = (uint8_t *)malloc(total_bytes);
    if (!raw) {
        jpeg_destroy_decompress(&cinfo);
        prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate JPEG decode buffer");
        return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
    }

    jpeg_start_decompress(&cinfo);
    uint32_t stride = cinfo.output_width * 3u;
    while (cinfo.output_scanline < cinfo.output_height) {
        JSAMPROW row_ptr = (JSAMPROW)(raw + (size_t)cinfo.output_scanline * (size_t)stride);
        jpeg_read_scanlines(&cinfo, &row_ptr, 1);
    }
    jpeg_finish_decompress(&cinfo);
    jpeg_destroy_decompress(&cinfo);

    out_buf->data = raw;
    out_buf->len = total_bytes;
    out_buf->width = cinfo.output_width;
    out_buf->height = cinfo.output_height;
    out_buf->stride = stride;
    out_buf->channels = 3;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

PrismNativeStatus prism_native_jpeg_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t quality,
    uint8_t subsampling,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    prism_clear_error(out_err);
    if (!out_buf) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "out_buf is null");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    if (!prism_validate_encode_input(pixels, pixels_len, width, height, stride, channels, limits, out_err)) {
        return out_err ? out_err->status : PRISM_NATIVE_ERR_INVALID_ARG;
    }
    if (quality < 1 || quality > 100) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "JPEG quality must be in [1, 100]");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }

    uint32_t eff_stride = stride == 0 ? width * (uint32_t)channels : stride;
    struct jpeg_compress_struct cinfo;
    PrismJpegErrorMgr jerr;
    unsigned char *mem_out = NULL;
    unsigned long mem_size = 0;
    uint8_t *rgb_row = NULL;

    cinfo.err = jpeg_std_error(&jerr.pub);
    jerr.pub.error_exit = prism_jpeg_error_exit;
    jerr.pub.emit_message = prism_jpeg_emit_message;
    jerr.msg[0] = '\0';

    if (setjmp(jerr.setjmp_buf)) {
        free(rgb_row);
        free(mem_out);
        jpeg_destroy_compress(&cinfo);
        prism_set_error(out_err, PRISM_NATIVE_ERR_INTERNAL, jerr.msg[0] ? jerr.msg : "libjpeg encode error");
        return PRISM_NATIVE_ERR_INTERNAL;
    }

    jpeg_create_compress(&cinfo);
    jpeg_mem_dest(&cinfo, &mem_out, &mem_size);

    cinfo.image_width = width;
    cinfo.image_height = height;
    if (channels == 1) {
        cinfo.input_components = 1;
        cinfo.in_color_space = JCS_GRAYSCALE;
    } else {
        cinfo.input_components = 3;
        cinfo.in_color_space = JCS_RGB;
    }

    jpeg_set_defaults(&cinfo);
    jpeg_set_quality(&cinfo, (int)quality, TRUE);

    if (channels != 1) {
        if (subsampling == 0) {
            cinfo.comp_info[0].h_samp_factor = 1;
            cinfo.comp_info[0].v_samp_factor = 1;
        } else if (subsampling == 1) {
            cinfo.comp_info[0].h_samp_factor = 2;
            cinfo.comp_info[0].v_samp_factor = 1;
        } else {
            cinfo.comp_info[0].h_samp_factor = 2;
            cinfo.comp_info[0].v_samp_factor = 2;
        }
    }

    if (channels == 4) {
        rgb_row = (uint8_t *)malloc((size_t)width * 3u);
        if (!rgb_row) {
            jpeg_destroy_compress(&cinfo);
            prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate JPEG RGB row scratch");
            return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
        }
    }

    jpeg_start_compress(&cinfo, TRUE);
    while (cinfo.next_scanline < cinfo.image_height) {
        const uint8_t *src = pixels + (size_t)cinfo.next_scanline * (size_t)eff_stride;
        if (channels == 4) {
            for (uint32_t x = 0; x < width; x++) {
                rgb_row[x * 3u + 0u] = src[x * 4u + 0u];
                rgb_row[x * 3u + 1u] = src[x * 4u + 1u];
                rgb_row[x * 3u + 2u] = src[x * 4u + 2u];
            }
            JSAMPROW rp = (JSAMPROW)rgb_row;
            jpeg_write_scanlines(&cinfo, &rp, 1);
        } else {
            JSAMPROW rp = (JSAMPROW)(uintptr_t)src;
            jpeg_write_scanlines(&cinfo, &rp, 1);
        }
    }
    jpeg_finish_compress(&cinfo);
    jpeg_destroy_compress(&cinfo);
    free(rgb_row);

    if (limits && limits->max_output_bytes > 0 && (uint64_t)mem_size > limits->max_output_bytes) {
        free(mem_out);
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "JPEG output exceeds max_output_bytes");
        return PRISM_NATIVE_ERR_RESOURCE_LIMIT;
    }

    out_buf->data = (uint8_t *)mem_out;
    out_buf->len = (size_t)mem_size;
    out_buf->width = width;
    out_buf->height = height;
    out_buf->stride = 0;
    out_buf->channels = 0;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

#else

PrismNativeStatus prism_native_jpeg_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    uint8_t strip_private_metadata,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)input;
    (void)input_len;
    (void)limits;
    (void)strip_private_metadata;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "JPEG native support not compiled (PRISM_HAVE_JPEG=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

PrismNativeStatus prism_native_jpeg_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t quality,
    uint8_t subsampling,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)pixels;
    (void)pixels_len;
    (void)width;
    (void)height;
    (void)stride;
    (void)channels;
    (void)quality;
    (void)subsampling;
    (void)limits;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "JPEG native support not compiled (PRISM_HAVE_JPEG=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

#endif

/* ============================================================================
 * WebP (libwebp)
 * ========================================================================== */

#if defined(PRISM_HAVE_WEBP) && PRISM_HAVE_WEBP

PrismNativeStatus prism_native_webp_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    prism_clear_error(out_err);
    if (!out_buf || !input || input_len == 0) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "invalid WebP decode arguments");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    int w = 0;
    int h = 0;
    if (!WebPGetInfo(input, input_len, &w, &h) || w <= 0 || h <= 0) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "invalid WebP header");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    size_t total_bytes = 0;
    if (!prism_validate_dims((uint32_t)w, (uint32_t)h, 4, limits, &total_bytes, out_err)) {
        return out_err ? out_err->status : PRISM_NATIVE_ERR_RESOURCE_LIMIT;
    }

    uint8_t *raw = (uint8_t *)malloc(total_bytes);
    if (!raw) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate WebP decode buffer");
        return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
    }

    int stride = w * 4;
    if (!WebPDecodeRGBAInto(input, input_len, raw, total_bytes, stride)) {
        free(raw);
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "WebPDecodeRGBAInto failed");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    out_buf->data = raw;
    out_buf->len = total_bytes;
    out_buf->width = (uint32_t)w;
    out_buf->height = (uint32_t)h;
    out_buf->stride = (uint32_t)stride;
    out_buf->channels = 4;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

PrismNativeStatus prism_native_webp_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t quality,
    uint8_t lossless,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    prism_clear_error(out_err);
    if (!out_buf) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "out_buf is null");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    if (!prism_validate_encode_input(pixels, pixels_len, width, height, stride, channels, limits, out_err)) {
        return out_err ? out_err->status : PRISM_NATIVE_ERR_INVALID_ARG;
    }
    if (channels != 3 && channels != 4) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "WebP encode requires 3 (RGB) or 4 (RGBA) channels");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    if (quality > 100) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "WebP quality must be in [0, 100]");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }

    uint32_t eff_stride = stride == 0 ? width * (uint32_t)channels : stride;
    uint8_t *webp_out = NULL;
    size_t webp_size = 0;

    if (lossless) {
        if (channels == 4) {
            webp_size = WebPEncodeLosslessRGBA(pixels, (int)width, (int)height, (int)eff_stride, &webp_out);
        } else {
            webp_size = WebPEncodeLosslessRGB(pixels, (int)width, (int)height, (int)eff_stride, &webp_out);
        }
    } else {
        float q = (float)quality;
        if (channels == 4) {
            webp_size = WebPEncodeRGBA(pixels, (int)width, (int)height, (int)eff_stride, q, &webp_out);
        } else {
            webp_size = WebPEncodeRGB(pixels, (int)width, (int)height, (int)eff_stride, q, &webp_out);
        }
    }

    if (webp_size == 0 || !webp_out) {
        if (webp_out) {
            WebPFree(webp_out);
        }
        prism_set_error(out_err, PRISM_NATIVE_ERR_INTERNAL, "WebP encode failed");
        return PRISM_NATIVE_ERR_INTERNAL;
    }

    if (limits && limits->max_output_bytes > 0 && (uint64_t)webp_size > limits->max_output_bytes) {
        WebPFree(webp_out);
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "WebP output exceeds max_output_bytes");
        return PRISM_NATIVE_ERR_RESOURCE_LIMIT;
    }

    uint8_t *owned = (uint8_t *)malloc(webp_size);
    if (!owned) {
        WebPFree(webp_out);
        prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate WebP output buffer");
        return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
    }
    memcpy(owned, webp_out, webp_size);
    WebPFree(webp_out);

    out_buf->data = owned;
    out_buf->len = webp_size;
    out_buf->width = width;
    out_buf->height = height;
    out_buf->stride = 0;
    out_buf->channels = 0;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

#else

PrismNativeStatus prism_native_webp_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)input;
    (void)input_len;
    (void)limits;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "WebP native support not compiled (PRISM_HAVE_WEBP=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

PrismNativeStatus prism_native_webp_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t quality,
    uint8_t lossless,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)pixels;
    (void)pixels_len;
    (void)width;
    (void)height;
    (void)stride;
    (void)channels;
    (void)quality;
    (void)lossless;
    (void)limits;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "WebP native support not compiled (PRISM_HAVE_WEBP=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

#endif

/* ============================================================================
 * TIFF (libtiff)
 * ========================================================================== */

#if defined(PRISM_HAVE_TIFF) && PRISM_HAVE_TIFF

typedef struct PrismTiffMemStream {
    uint8_t *data;
    toff_t size;
    toff_t capacity;
    toff_t pos;
    int writable;
    uint64_t max_output_bytes;
    int limit_exceeded;
} PrismTiffMemStream;

static tsize_t prism_tiff_read(thandle_t handle, tdata_t buf, tsize_t size) {
    PrismTiffMemStream *s = (PrismTiffMemStream *)handle;
    if (size <= 0 || s->pos >= s->size) {
        return 0;
    }
    toff_t avail = s->size - s->pos;
    toff_t to_read = (toff_t)size < avail ? (toff_t)size : avail;
    memcpy(buf, s->data + s->pos, (size_t)to_read);
    s->pos += to_read;
    return (tsize_t)to_read;
}

static tsize_t prism_tiff_write(thandle_t handle, tdata_t buf, tsize_t size) {
    PrismTiffMemStream *s = (PrismTiffMemStream *)handle;
    if (!s->writable || size < 0) {
        return -1;
    }
    toff_t end_pos = s->pos + (toff_t)size;
    if (s->max_output_bytes > 0 && (uint64_t)end_pos > s->max_output_bytes) {
        s->limit_exceeded = 1;
        return -1;
    }
    if (end_pos > s->capacity) {
        toff_t new_cap = s->capacity == 0 ? 4096 : s->capacity;
        while (new_cap < end_pos) {
            if (new_cap > (toff_t)(SIZE_MAX / 2)) {
                return -1;
            }
            new_cap *= 2;
        }
        uint8_t *next = (uint8_t *)realloc(s->data, (size_t)new_cap);
        if (!next) {
            return -1;
        }
        s->data = next;
        s->capacity = new_cap;
    }
    memcpy(s->data + s->pos, buf, (size_t)size);
    s->pos = end_pos;
    if (end_pos > s->size) {
        s->size = end_pos;
    }
    return size;
}

static toff_t prism_tiff_seek(thandle_t handle, toff_t offset, int whence) {
    PrismTiffMemStream *s = (PrismTiffMemStream *)handle;
    toff_t next = 0;
    if (whence == SEEK_SET) {
        next = offset;
    } else if (whence == SEEK_CUR) {
        next = s->pos + offset;
    } else if (whence == SEEK_END) {
        next = s->size + offset;
    } else {
        return (toff_t)-1;
    }
    if (next < 0) {
        return (toff_t)-1;
    }
    s->pos = next;
    return s->pos;
}

static int prism_tiff_close(thandle_t handle) {
    (void)handle;
    return 0;
}

static toff_t prism_tiff_size(thandle_t handle) {
    PrismTiffMemStream *s = (PrismTiffMemStream *)handle;
    return s->size;
}

static int prism_tiff_map(thandle_t handle, tdata_t *base, toff_t *size) {
    (void)handle;
    (void)base;
    (void)size;
    return 0;
}

static void prism_tiff_unmap(thandle_t handle, tdata_t base, toff_t size) {
    (void)handle;
    (void)base;
    (void)size;
}

static void prism_tiff_silent_handler(const char *module, const char *fmt, va_list ap) {
    (void)module;
    (void)fmt;
    (void)ap;
}

PrismNativeStatus prism_native_tiff_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    prism_clear_error(out_err);
    if (!out_buf || !input || input_len == 0) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "invalid TIFF decode arguments");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    TIFFSetErrorHandler(prism_tiff_silent_handler);
    TIFFSetWarningHandler(prism_tiff_silent_handler);

    PrismTiffMemStream stream;
    stream.data = (uint8_t *)(uintptr_t)input;
    stream.size = (toff_t)input_len;
    stream.capacity = (toff_t)input_len;
    stream.pos = 0;
    stream.writable = 0;
    stream.max_output_bytes = 0;
    stream.limit_exceeded = 0;

    TIFF *tif = TIFFClientOpen(
        "prism-mem",
        "rm",
        (thandle_t)&stream,
        prism_tiff_read,
        prism_tiff_write,
        prism_tiff_seek,
        prism_tiff_close,
        prism_tiff_size,
        prism_tiff_map,
        prism_tiff_unmap
    );
    if (!tif) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "failed to open TIFF stream");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    uint32_t w = 0;
    uint32_t h = 0;
    if (!TIFFGetField(tif, TIFFTAG_IMAGEWIDTH, &w) || !TIFFGetField(tif, TIFFTAG_IMAGELENGTH, &h)) {
        TIFFClose(tif);
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "missing TIFF width or height tag");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }

    size_t total_bytes = 0;
    if (!prism_validate_dims(w, h, 4, limits, &total_bytes, out_err)) {
        TIFFClose(tif);
        return out_err ? out_err->status : PRISM_NATIVE_ERR_RESOURCE_LIMIT;
    }

    size_t npixels = (size_t)w * (size_t)h;
    uint32_t *raster = (uint32_t *)malloc(npixels * sizeof(uint32_t));
    if (!raster) {
        TIFFClose(tif);
        prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate TIFF raster buffer");
        return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
    }

    if (!TIFFReadRGBAImageOriented(tif, w, h, raster, ORIENTATION_TOPLEFT, 1)) {
        free(raster);
        TIFFClose(tif);
        prism_set_error(out_err, PRISM_NATIVE_ERR_CORRUPT_DATA, "TIFFReadRGBAImageOriented failed");
        return PRISM_NATIVE_ERR_CORRUPT_DATA;
    }
    TIFFClose(tif);

    uint8_t *rgba = (uint8_t *)malloc(total_bytes);
    if (!rgba) {
        free(raster);
        prism_set_error(out_err, PRISM_NATIVE_ERR_OUT_OF_MEMORY, "failed to allocate TIFF RGBA output");
        return PRISM_NATIVE_ERR_OUT_OF_MEMORY;
    }

    for (size_t i = 0; i < npixels; i++) {
        uint32_t px = raster[i];
        rgba[i * 4u + 0u] = (uint8_t)TIFFGetR(px);
        rgba[i * 4u + 1u] = (uint8_t)TIFFGetG(px);
        rgba[i * 4u + 2u] = (uint8_t)TIFFGetB(px);
        rgba[i * 4u + 3u] = (uint8_t)TIFFGetA(px);
    }
    free(raster);

    out_buf->data = rgba;
    out_buf->len = total_bytes;
    out_buf->width = w;
    out_buf->height = h;
    out_buf->stride = w * 4u;
    out_buf->channels = 4;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

PrismNativeStatus prism_native_tiff_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t compression,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    prism_clear_error(out_err);
    if (!out_buf) {
        prism_set_error(out_err, PRISM_NATIVE_ERR_INVALID_ARG, "out_buf is null");
        return PRISM_NATIVE_ERR_INVALID_ARG;
    }
    memset(out_buf, 0, sizeof(*out_buf));

    if (!prism_validate_encode_input(pixels, pixels_len, width, height, stride, channels, limits, out_err)) {
        return out_err ? out_err->status : PRISM_NATIVE_ERR_INVALID_ARG;
    }

    TIFFSetErrorHandler(prism_tiff_silent_handler);
    TIFFSetWarningHandler(prism_tiff_silent_handler);

    PrismTiffMemStream stream;
    stream.data = NULL;
    stream.size = 0;
    stream.capacity = 0;
    stream.pos = 0;
    stream.writable = 1;
    stream.max_output_bytes = limits ? limits->max_output_bytes : 0;
    stream.limit_exceeded = 0;

    TIFF *tif = TIFFClientOpen(
        "prism-mem-w",
        "wm",
        (thandle_t)&stream,
        prism_tiff_read,
        prism_tiff_write,
        prism_tiff_seek,
        prism_tiff_close,
        prism_tiff_size,
        prism_tiff_map,
        prism_tiff_unmap
    );
    if (!tif) {
        free(stream.data);
        prism_set_error(out_err, PRISM_NATIVE_ERR_INTERNAL, "failed to create TIFF writer");
        return PRISM_NATIVE_ERR_INTERNAL;
    }

    uint16_t comp_tag = COMPRESSION_NONE;
    if (compression == 1) {
        comp_tag = COMPRESSION_DEFLATE;
    } else if (compression == 2) {
        comp_tag = COMPRESSION_LZW;
    }

    TIFFSetField(tif, TIFFTAG_IMAGEWIDTH, width);
    TIFFSetField(tif, TIFFTAG_IMAGELENGTH, height);
    TIFFSetField(tif, TIFFTAG_SAMPLESPERPIXEL, (uint16_t)channels);
    TIFFSetField(tif, TIFFTAG_BITSPERSAMPLE, (uint16_t)8);
    TIFFSetField(tif, TIFFTAG_ORIENTATION, ORIENTATION_TOPLEFT);
    TIFFSetField(tif, TIFFTAG_PLANARCONFIG, PLANARCONFIG_CONTIG);
    TIFFSetField(tif, TIFFTAG_COMPRESSION, comp_tag);
    if (channels == 1) {
        TIFFSetField(tif, TIFFTAG_PHOTOMETRIC, PHOTOMETRIC_MINISBLACK);
    } else {
        TIFFSetField(tif, TIFFTAG_PHOTOMETRIC, PHOTOMETRIC_RGB);
        if (channels == 4) {
            uint16_t extra = EXTRASAMPLE_UNASSALPHA;
            TIFFSetField(tif, TIFFTAG_EXTRASAMPLES, (uint16_t)1, &extra);
        }
    }
    TIFFSetField(tif, TIFFTAG_ROWSPERSTRIP, TIFFDefaultStripSize(tif, width * (uint32_t)channels));

    uint32_t eff_stride = stride == 0 ? width * (uint32_t)channels : stride;
    for (uint32_t y = 0; y < height; y++) {
        uint8_t *row_ptr = (uint8_t *)(uintptr_t)(pixels + (size_t)y * (size_t)eff_stride);
        if (TIFFWriteScanline(tif, row_ptr, y, 0) < 0) {
            int lim_hit = stream.limit_exceeded;
            TIFFClose(tif);
            free(stream.data);
            if (lim_hit) {
                prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "TIFF output exceeds max_output_bytes");
                return PRISM_NATIVE_ERR_RESOURCE_LIMIT;
            }
            prism_set_error(out_err, PRISM_NATIVE_ERR_INTERNAL, "TIFFWriteScanline failed");
            return PRISM_NATIVE_ERR_INTERNAL;
        }
    }

    if (TIFFFlush(tif) != 1 || stream.limit_exceeded) {
        int lim_hit = stream.limit_exceeded;
        TIFFClose(tif);
        free(stream.data);
        if (lim_hit) {
            prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "TIFF output exceeds max_output_bytes");
            return PRISM_NATIVE_ERR_RESOURCE_LIMIT;
        }
        prism_set_error(out_err, PRISM_NATIVE_ERR_INTERNAL, "TIFFFlush failed");
        return PRISM_NATIVE_ERR_INTERNAL;
    }

    TIFFClose(tif);
    if (limits && limits->max_output_bytes > 0 && (uint64_t)stream.size > limits->max_output_bytes) {
        free(stream.data);
        prism_set_error(out_err, PRISM_NATIVE_ERR_RESOURCE_LIMIT, "TIFF output exceeds max_output_bytes");
        return PRISM_NATIVE_ERR_RESOURCE_LIMIT;
    }

    out_buf->data = stream.data;
    out_buf->len = (size_t)stream.size;
    out_buf->width = width;
    out_buf->height = height;
    out_buf->stride = 0;
    out_buf->channels = 0;
    out_buf->orientation = 1;
    out_buf->free_fn = prism_libc_free;
    return PRISM_NATIVE_OK;
}

#else

PrismNativeStatus prism_native_tiff_decode(
    const uint8_t *input,
    size_t input_len,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)input;
    (void)input_len;
    (void)limits;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "TIFF native support not compiled (PRISM_HAVE_TIFF=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

PrismNativeStatus prism_native_tiff_encode(
    const uint8_t *pixels,
    size_t pixels_len,
    uint32_t width,
    uint32_t height,
    uint32_t stride,
    uint8_t channels,
    uint8_t compression,
    const PrismNativeLimits *limits,
    PrismNativeBuffer *out_buf,
    PrismNativeError *out_err
) {
    (void)pixels;
    (void)pixels_len;
    (void)width;
    (void)height;
    (void)stride;
    (void)channels;
    (void)compression;
    (void)limits;
    (void)out_buf;
    prism_set_error(out_err, PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT, "TIFF native support not compiled (PRISM_HAVE_TIFF=0)");
    return PRISM_NATIVE_ERR_UNSUPPORTED_FORMAT;
}

#endif
