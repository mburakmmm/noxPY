#include "include/prism_native_abi.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef PRISM_HAVE_JPEG
#define PRISM_HAVE_JPEG 0
#endif

#ifndef PRISM_HAVE_WEBP
#define PRISM_HAVE_WEBP 0
#endif

#ifndef PRISM_HAVE_TIFF
#define PRISM_HAVE_TIFF 0
#endif

static int prism_hex_nibble(char ch) {
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
    return -1;
}

static int prism_decode_hex_buf(const char *hex, uint8_t **out_buf, size_t *out_len) {
    if (!hex) return -1;
    size_t hlen = strlen(hex);
    if ((hlen & 1u) != 0u || hlen == 0u) return -1;
    size_t blen = hlen / 2u;
    uint8_t *buf = (uint8_t *)malloc(blen);
    if (!buf) return -2;
    for (size_t i = 0; i < blen; i++) {
        int hi = prism_hex_nibble(hex[i * 2u]);
        int lo = prism_hex_nibble(hex[i * 2u + 1u]);
        if (hi < 0 || lo < 0) {
            free(buf);
            return -1;
        }
        buf[i] = (uint8_t)((hi << 4) | lo);
    }
    *out_buf = buf;
    *out_len = blen;
    return 0;
}

static int64_t prism_write_hex_out(const uint8_t *data, size_t len, char *out_hex, int64_t out_cap) {
    static const char kHex[] = "0123456789abcdef";
    if (!data || !out_hex || out_cap <= 0) return -1;
    if (len > ((size_t)out_cap - 1u) / 2u) return -5;
    for (size_t i = 0; i < len; i++) {
        uint8_t b = data[i];
        out_hex[i * 2u] = kHex[(b >> 4) & 0x0Fu];
        out_hex[i * 2u + 1u] = kHex[b & 0x0Fu];
    }
    out_hex[len * 2u] = '\0';
    return (int64_t)(len * 2u);
}

static PrismNativeLimits prism_default_limits(void) {
    PrismNativeLimits lim;
    lim.max_width = 8192u;
    lim.max_height = 8192u;
    lim.max_pixels = 8192ull * 8192ull;
    lim.max_decoded_bytes = 256ull * 1024ull * 1024ull;
    lim.max_output_bytes = 64ull * 1024ull * 1024ull;
    lim.max_metadata_bytes = 0u;
    lim.max_work_ms = 0u;
    return lim;
}

int64_t prism_py_abi_version(void) {
    return (int64_t)prism_native_abi_version();
}

int64_t prism_py_have_jpeg(void) {
    return (int64_t)PRISM_HAVE_JPEG;
}

int64_t prism_py_have_webp(void) {
    return (int64_t)PRISM_HAVE_WEBP;
}

int64_t prism_py_have_tiff(void) {
    return (int64_t)PRISM_HAVE_TIFF;
}

int64_t prism_py_jpeg_encode_hex(
    const char *rgb_hex,
    int64_t width,
    int64_t height,
    int64_t quality,
    char *out_hex,
    int64_t out_cap
) {
    if (width <= 0 || height <= 0 || quality < 1 || quality > 100) return -1;
    uint8_t *pixels = NULL;
    size_t len = 0;
    if (prism_decode_hex_buf(rgb_hex, &pixels, &len) != 0) return -1;

    PrismNativeBuffer enc = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = prism_default_limits();
    uint32_t w = (uint32_t)width;
    uint32_t h = (uint32_t)height;
    PrismNativeStatus st = prism_native_jpeg_encode(
        pixels, len, w, h, w * 3u, 3u, (uint8_t)quality, 0u, &lim, &enc, &err
    );
    free(pixels);
    if (st != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&enc);
        return -(int64_t)st;
    }
    int64_t written = prism_write_hex_out(enc.data, enc.len, out_hex, out_cap);
    prism_native_free_buffer(&enc);
    return written;
}

int64_t prism_py_jpeg_decode_packed(const char *jpeg_hex) {
    uint8_t *raw = NULL;
    size_t len = 0;
    if (prism_decode_hex_buf(jpeg_hex, &raw, &len) != 0) return -1;

    PrismNativeBuffer dec = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = prism_default_limits();
    PrismNativeStatus st = prism_native_jpeg_decode(raw, len, &lim, 1u, &dec, &err);
    free(raw);
    if (st != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&dec);
        return -(int64_t)st;
    }
    int64_t packed = ((int64_t)dec.width << 24) | ((int64_t)dec.height << 8) | (int64_t)dec.channels;
    prism_native_free_buffer(&dec);
    return packed;
}

int64_t prism_py_webp_encode_hex(
    const char *rgba_hex,
    int64_t width,
    int64_t height,
    int64_t quality,
    int64_t lossless,
    char *out_hex,
    int64_t out_cap
) {
    if (width <= 0 || height <= 0 || quality < 0 || quality > 100) return -1;
    uint8_t *pixels = NULL;
    size_t len = 0;
    if (prism_decode_hex_buf(rgba_hex, &pixels, &len) != 0) return -1;

    PrismNativeBuffer enc = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = prism_default_limits();
    uint32_t w = (uint32_t)width;
    uint32_t h = (uint32_t)height;
    PrismNativeStatus st = prism_native_webp_encode(
        pixels, len, w, h, w * 4u, 4u, (uint8_t)quality, lossless ? 1u : 0u, &lim, &enc, &err
    );
    free(pixels);
    if (st != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&enc);
        return -(int64_t)st;
    }
    int64_t written = prism_write_hex_out(enc.data, enc.len, out_hex, out_cap);
    prism_native_free_buffer(&enc);
    return written;
}

int64_t prism_py_webp_decode_hex(const char *webp_hex, char *out_hex, int64_t out_cap) {
    uint8_t *raw = NULL;
    size_t len = 0;
    if (prism_decode_hex_buf(webp_hex, &raw, &len) != 0) return -1;

    PrismNativeBuffer dec = {0};
    PrismNativeError err = {0};
    PrismNativeLimits lim = prism_default_limits();
    PrismNativeStatus st = prism_native_webp_decode(raw, len, &lim, &dec, &err);
    free(raw);
    if (st != PRISM_NATIVE_OK) {
        prism_native_free_buffer(&dec);
        return -(int64_t)st;
    }
    int64_t written = prism_write_hex_out(dec.data, dec.len, out_hex, out_cap);
    prism_native_free_buffer(&dec);
    return written;
}
