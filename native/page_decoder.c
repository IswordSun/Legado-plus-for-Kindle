#define _POSIX_C_SOURCE 200809L
#include <mupdf/fitz.h>
#include "fixed_epub_page.h"
#include "fixed_page_limits.h"
#include <errno.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#ifdef __linux__
#include <signal.h>
#include <sys/prctl.h>
#include <unistd.h>
#endif

enum { PAGE_COUNT = 16384, PAGE_STORE = 16 * 1024 * 1024 };
enum { OUTLINE_ITEMS = 4096, OUTLINE_DEPTH = 64, OUTLINE_TITLE = 180 };

typedef struct {
    int page, width, height, scale, crop, x, y;
} view;

static int number(const char *text, int max, int *value) {
    char *end;
    errno = 0;
    long parsed = strtol(text, &end, 10);
    if (errno || end == text || *end || parsed < 0 || parsed > max) return -1;
    *value = (int)parsed;
    return 0;
}

static void metadata(fz_context *ctx, fz_document *doc, const char *key) {
    char buf[256] = {0};
    if (fz_lookup_metadata(ctx, doc, key, buf, sizeof(buf)) < 0) buf[0] = 0;
    buf[sizeof(buf) - 1] = 0;
    for (char *at = buf; *at; at++) {
        if ((unsigned char)*at < 32 || *at == 127) *at = ' ';
    }
    puts(buf);
}

static int write_outline_rows(fz_context *ctx, fz_document *doc, fz_outline_iterator *iter,
                              int pages, unsigned depth, unsigned *remaining) {
    do {
        fz_outline_item *item = fz_outline_iterator_item(ctx, iter);
        if (!item) break;
        --*remaining;
        if (item->title) {
            int page = -1;
            if (item->uri && item->uri[0] == '#') {
                fz_location target = fz_resolve_link(ctx, doc, item->uri, NULL, NULL);
                if (target.chapter == 0 && target.page >= 0 && target.page < pages) page = target.page;
            }
            size_t length = strnlen(item->title, OUTLINE_TITLE);
            while (length && ((unsigned char)item->title[length] & 0xc0) == 0x80) length--;
            if (length) {
                printf("%d\t%u\t", page, depth > 6 ? 6 : depth);
                for (size_t i = 0; i < length; i++) {
                    unsigned char ch = (unsigned char)item->title[i];
                    putchar(ch < 32 || ch == 127 ? ' ' : ch);
                }
                putchar('\n');
                if (ferror(stdout)) return -1;
            }
        }
        if (*remaining && depth < OUTLINE_DEPTH) {
            int down = fz_outline_iterator_down(ctx, iter);
            if (down == FZ_OUTLINE_ITERATOR_AT_ITEM &&
                write_outline_rows(ctx, doc, iter, pages, depth + 1, remaining)) return -1;
            if (down >= 0 && fz_outline_iterator_up(ctx, iter) != FZ_OUTLINE_ITERATOR_AT_ITEM)
                return -1;
        }
    } while (*remaining && fz_outline_iterator_next(ctx, iter) == FZ_OUTLINE_ITERATOR_AT_ITEM);
    return 0;
}

static fz_rect crop_bounds(fz_context *ctx, fz_page *page, fz_display_list *list, fz_rect bounds) {
    float scale = 360.0f / fmaxf(bounds.x1 - bounds.x0, bounds.y1 - bounds.y0);
    fz_pixmap *preview = list ? fz_new_pixmap_from_display_list(ctx, list, fz_scale(scale, scale), fz_device_gray(ctx), 0) :
                         fz_new_pixmap_from_page(ctx, page, fz_scale(scale, scale), fz_device_gray(ctx), 0);
    int w = fz_pixmap_width(ctx, preview), h = fz_pixmap_height(ctx, preview);
    int stride = fz_pixmap_stride(ctx, preview);
    const unsigned char *pixels = fz_pixmap_samples(ctx, preview);
    int left = w, right = -1, top = h, bottom = -1;
    for (int y = 0; y < h; y++) {
        const unsigned char *row = pixels + y * stride;
        int first = w, last = -1;
        for (int x = 0; x < w; x++) {
            if (row[x] < 220) {
                if (first == w) first = x;
                last = x;
            }
        }
        if (last <= first) continue;
        if (first < left) left = first;
        if (last > right) right = last;
        if (y < top) top = y;
        bottom = y;
    }
    if (right - left > 6 && bottom - top > 6) {
        int ox = fz_pixmap_x(ctx, preview), oy = fz_pixmap_y(ctx, preview);
        fz_rect ink = {(ox + left - 4) / scale, (oy + top - 4) / scale,
                       (ox + right + 5) / scale, (oy + bottom + 5) / scale};
        bounds = fz_intersect_rect(bounds, ink);
    }
    fz_drop_pixmap(ctx, preview);
    return bounds;
}

#ifdef KL_ANDROID_PAGES
// A search owns its own read-only document. Requests and replies use big-endian
// words. No page text, query or user data is stored in the raster cache.
#include <arpa/inet.h>
enum { TEXT_LIMIT = 1024 * 1024, HIT_LIMIT = 128 };

static int page_text(fz_context *ctx, fz_document *doc, unsigned page_no,
                     unsigned start, unsigned end, int crop) {
    fz_page *page = NULL;
    fz_stext_page *text = NULL;
    fz_buffer *buf = NULL;
    uint32_t rows[HIT_LIMIT * 4];
    unsigned n = 0, at = 0;
    int failed = 0;
    fz_var(page);
    fz_var(text);
    fz_var(buf);
    fz_var(failed);
    fz_try(ctx) {
        page = fz_load_page(ctx, doc, page_no);
        fz_rect bounds = fz_bound_page(ctx, page);
        float w = bounds.x1 - bounds.x0, h = bounds.y1 - bounds.y0;
        if (!(w > 0 && h > 0 && w <= 100000 && h <= 100000))
            fz_throw(ctx, FZ_ERROR_FORMAT, "invalid page size");
        if (crop && end > start) bounds = crop_bounds(ctx, page, NULL, bounds);
        text = fz_new_stext_page_from_page(ctx, page, NULL);
        buf = fz_new_buffer(ctx, 4096);
        for (fz_stext_block *block = text->first_block; block; block = block->next) {
            if (block->type != FZ_STEXT_BLOCK_TEXT) continue;
            for (fz_stext_line *line = block->u.t.first_line; line; line = line->next) {
                if (!line->first_char) continue;
                if (at) {
                    fz_append_byte(ctx, buf, '\n');
                    at++;
                }
                fz_rect box = fz_empty_rect;
                for (fz_stext_char *ch = line->first_char; ch; ch = ch->next) {
                    int c = ch->c;
                    if (c <= 0 || c > 0x10ffff || (c >= 0xd800 && c <= 0xdfff)) c = 0xfffd;
                    if (at >= start && at < end)
                        box = fz_union_rect(box, fz_rect_from_quad(ch->quad));
                    at += c > 0xffff ? 2 : 1; // Java UTF-16 positions
                    fz_append_rune(ctx, buf, c);
                    if (fz_buffer_storage(ctx, buf, NULL) > TEXT_LIMIT)
                        fz_throw(ctx, FZ_ERROR_LIMIT, "oversize text layer");
                }
                box = fz_intersect_rect(box, bounds);
                if (n < HIT_LIMIT && !fz_is_empty_rect(box) && fz_is_valid_rect(box)) {
                    float sx = 1000000 / (bounds.x1 - bounds.x0), sy = 1000000 / (bounds.y1 - bounds.y0);
                    float xy[] = {(box.x0-bounds.x0)*sx, (box.y0-bounds.y0)*sy,
                                  (box.x1-bounds.x0)*sx, (box.y1-bounds.y0)*sy};
                    int ok = 1;
                    for (int i = 0; i < 4; i++) {
                        if (!isfinite(xy[i])) { ok = 0; break; }
                        rows[n*4+i] = htonl((unsigned)fminf(1000000, fmaxf(xy[i], 0)));
                    }
                    if (ok) n++;
                }
            }
        }
        unsigned char *data;
        size_t len = fz_buffer_storage(ctx, buf, &data);
        uint32_t header[] = {htonl(4 + 16*n + len), htonl(n)};
        failed = fwrite(header, sizeof(header), 1, stdout) != 1 ||
                 fwrite(rows, 16, n, stdout) != n || (len && fwrite(data, 1, len, stdout) != len);
    }
    fz_always(ctx) {
        fz_drop_buffer(ctx, buf);
        fz_drop_stext_page(ctx, text);
        fz_drop_page(ctx, page);
    }
    fz_catch(ctx) {
        // A failed page is distinct from a scanned page with no text layer.
        uint32_t zero = 0;
        failed = fwrite(&zero, sizeof(zero), 1, stdout) != 1;
    }
    return failed;
}

static int search_pages(fz_context *ctx, fz_document *doc, unsigned pages) {
    uint32_t request[4];
    while (fread(request, sizeof(request), 1, stdin) == 1) {
        unsigned index = ntohl(request[0]), start = ntohl(request[1]), end = ntohl(request[2]);
        if (index >= pages || start > end || end > TEXT_LIMIT || end-start > HIT_LIMIT ||
            page_text(ctx, doc, index, start, end, request[3] != 0) || fflush(stdout)) return 1;
    }
    return ferror(stdin);
}
#endif

static int write_link(unsigned slot, fz_rect rect, const char *href, const kl_epub_area *area, size_t *remaining) {
    if (!fz_is_valid_rect(rect) || fz_is_empty_rect(rect) || strpbrk(href, "\t\r\n")) return 0;
    fz_irect box = fz_round_rect(rect);
    if (fz_is_empty_irect(box)) return 0;
    char row[64 + 13 * KL_FIXED_AREA_COORDS];
    int used = snprintf(row, sizeof(row), "%u %d %d %d %d", slot, box.x0, box.y0, box.x1, box.y1);
    if (used <= 0 || (size_t)used >= sizeof(row) - 2) return 0;
    if (area) {
        row[used++] = ' ';
        row[used++] = area->shape;
        for (unsigned i = 0; i < area->count; i++) {
            float coord = area->coords[i] * KL_FIXED_AREA_SUBPIXELS;
            if (!isfinite(coord) || fabsf(coord) > KL_FIXED_AREA_LIMIT) return 0;
            long value = lroundf(coord);
            if (area->shape == 'c' && i == 2 && value <= 0) return 0;
            int n = snprintf(row + used, sizeof(row) - (size_t)used, " %ld", value);
            if (n <= 0 || (size_t)n >= sizeof(row) - (size_t)used) return 0;
            used += n;
        }
    }
    size_t bytes = (size_t)used + strlen(href) + 2;
    if (bytes > *remaining) return 0;
    printf("%.*s\t%s\n", used, row, href);
    *remaining -= bytes;
    return 1;
}

static void write_links(const kl_epub_page_links *links, fz_matrix transform, fz_irect clip) {
    unsigned count = 0;
    size_t remaining = KL_FIXED_LINK_HEADER - 128;
    fz_rect viewport = fz_rect_from_irect(clip);
    for (unsigned slot = 0; slot < 2 && count < KL_FIXED_LINKS; slot++) {
        for (kl_epub_area *area = links->areas[slot]; area && count < KL_FIXED_LINKS; area = area->next) {
            kl_epub_transform_area(area, transform, viewport);
            count += write_link(slot, area->bounds, area->href, area, &remaining);
        }
        for (fz_link *link = links->slots[slot]; link && count < KL_FIXED_LINKS; link = link->next) {
            fz_rect rect = fz_intersect_rect(fz_transform_rect(link->rect, transform), viewport);
            count += write_link(slot, rect, link->uri, NULL, &remaining);
        }
    }
    putchar('\n');
}

static int render(fz_context *ctx, fz_document *doc, fz_display_list *list, view v, int cover,
                  kl_epub_page_links *links) {
    fz_page *page = NULL;
    fz_pixmap *pixmap = NULL;
    fz_device *draw = NULL;
    fz_output *png = NULL;
    unsigned char *row = NULL;
    int failed = 0;
    fz_var(page);
    fz_var(pixmap);
    fz_var(draw);
    fz_var(png);
    fz_var(row);
    fz_var(failed);
    fz_try(ctx) {
        if (!list) page = fz_load_page(ctx, doc, v.page);
        fz_rect bounds = list ? fz_bound_display_list(ctx, list) : fz_bound_page(ctx, page);
        float w = bounds.x1 - bounds.x0, h = bounds.y1 - bounds.y0;
        if (!isfinite(w) || !isfinite(h) || w <= 0 || h <= 0 || w > 100000 || h > 100000)
            fz_throw(ctx, FZ_ERROR_FORMAT, "invalid page size");
        if (v.crop) bounds = crop_bounds(ctx, page, list, bounds);
        w = bounds.x1 - bounds.x0;
        h = bounds.y1 - bounds.y0;
        float width_scale = v.width / w, height_scale = v.height / h;
        float scale = v.scale ? width_scale * v.scale / 100.0f : fminf(width_scale, height_scale);
        if (!isfinite(scale) || w * scale > 100000 || h * scale > 100000)
            fz_throw(ctx, FZ_ERROR_LIMIT, "page zoom exceeds the viewport range");

        int scaled_w = (int)ceilf(w * scale), scaled_h = (int)ceilf(h * scale);
        int max_x = scaled_w > v.width ? scaled_w - v.width : 0;
        int max_y = scaled_h > v.height ? scaled_h - v.height : 0;
        if (v.x > max_x) v.x = max_x;
        if (v.y > max_y) v.y = max_y;
        int x = max_x ? -v.x : (v.width - scaled_w) / 2;
        int y = max_y ? -v.y : (v.height - scaled_h) / 2;
        fz_irect clip = fz_intersect_irect((fz_irect){0, 0, v.width, v.height},
                                         (fz_irect){x, y, x + scaled_w, y + scaled_h});
#ifdef KL_ANDROID_PAGES
        // Android displays the complete viewport as a single bitmap. Keep
        // the white gutters in that bitmap so links use the same coordinates.
        if (links || (doc && !cover)) {
            // The Android fit-width gesture needs the page bounds before padding.
            if (doc && (printf("%d %d\n", scaled_w, scaled_h) < 0 || fflush(stdout)))
                fz_throw(ctx, FZ_ERROR_SYSTEM, "page bounds output failed");
            pixmap = fz_new_pixmap(ctx, fz_device_rgb(ctx), v.width, v.height, NULL, 0);
            cover = 1;
        } else
#endif
        // Keep the master cover in color for other displays. Ordinary Kindle
        // pages and scaled inline images retain their one-channel memory budget.
        pixmap = fz_new_pixmap_with_bbox(ctx, cover == 1 ? fz_device_rgb(ctx) : fz_device_gray(ctx), clip, NULL, 0);
        fz_clear_pixmap_with_value(ctx, pixmap, 255);
        draw = fz_new_draw_device(ctx, fz_identity, pixmap);
        fz_matrix transform = fz_make_matrix(scale, 0, 0, scale, x - bounds.x0 * scale, y - bounds.y0 * scale);
        if (list) fz_run_display_list(ctx, list, draw, transform, fz_rect_from_irect(clip), NULL);
        else fz_run_page(ctx, page, draw, transform, NULL);
        fz_close_device(ctx, draw);

        if (cover) {
#ifdef KL_ANDROID_PAGES
            if (links) {
                write_links(links, transform, clip);
                if (fflush(stdout)) fz_throw(ctx, FZ_ERROR_SYSTEM, "link output failed");
            }
#endif
            png = fz_stdout(ctx);
            fz_write_pixmap_as_png(ctx, png, pixmap);
            fz_close_output(ctx, png);
        } else {
            int stride = fz_pixmap_stride(ctx, pixmap);
            const unsigned char *pixels = fz_pixmap_samples(ctx, pixmap);
            row = fz_malloc(ctx, (size_t)v.width);
            printf("%d %d %d %d\n", max_x, max_y, v.x, v.y);
            if (links) write_links(links, transform, clip);
            for (int yy = 0; yy < v.height; yy++) {
                memset(row, 255, (size_t)v.width);
                if (yy >= clip.y0 && yy < clip.y1)
                    memcpy(row + clip.x0, pixels + (yy - clip.y0) * stride, (size_t)(clip.x1 - clip.x0));
                if (fwrite(row, 1, (size_t)v.width, stdout) != (size_t)v.width)
                    fz_throw(ctx, FZ_ERROR_SYSTEM, "page output failed");
            }
        }
    }
    fz_always(ctx) {
        fz_free(ctx, row);
        fz_drop_output(ctx, png);
        fz_drop_device(ctx, draw);
        fz_drop_pixmap(ctx, pixmap);
        fz_drop_page(ctx, page);
    }
    fz_catch(ctx) {
        fprintf(stderr, "%s\n", fz_caught_message(ctx));
        failed = 1;
    }
    return failed;
}

int main(int argc, char *argv[]) {
    int info = argc == 3 && !strcmp(argv[1], "info");
#ifdef KL_ANDROID_PAGES
    int text = argc == 3 && !strcmp(argv[1], "pdf-text");
#else
    int text = 0;
#endif
    int cover = argc == 3 && !strcmp(argv[1], "cover");
    int outline = argc == 3 && !strcmp(argv[1], "outline");
    int epub_cover = argc > 3 && !strcmp(argv[1], "epub-cover");
    if (argc > 3 && !strcmp(argv[1], "epub-inline")) epub_cover = 2;
    int epub_links = argc > 3 && !strcmp(argv[1], "epub-render-links");
    int epub = epub_cover || epub_links || (argc > 3 && !strcmp(argv[1], "epub-render"));
    int spread = epub && !strcmp(argv[3], "spread");
    if (epub && ((spread && (argc != 18 || epub_cover)) || (!spread && (argc != 14 || strcmp(argv[3], "single")))))
        return 1;
    view v = {.width = 224, .height = 336};
    if (!info && !cover && !outline && !text && ((!epub && (argc != 10 || strcmp(argv[1], "render") ||
        number(argv[3], PAGE_COUNT - 1, &v.page))) || number(argv[4], 4096, &v.width) ||
        number(argv[5], 4096, &v.height) || number(argv[6], 300, &v.scale) ||
        number(argv[7], 1, &v.crop) || number(argv[8], 100000, &v.x) ||
        number(argv[9], 100000, &v.y) || !v.width || !v.height || v.width * v.height > KL_FIXED_NATIVE_PIXELS ||
        (v.scale && v.scale < 100))) return 1;

    const struct rlimit cpu = {25, 25};
    if (setrlimit(RLIMIT_CPU, &cpu)) return 1;
#ifdef __linux__
    const struct rlimit memory = {192U * 1024U * 1024U, 192U * 1024U * 1024U};
    pid_t parent = getppid();
    if (parent == 1 || prctl(PR_SET_PDEATHSIG, SIGKILL, 0, 0, 0) ||
        getppid() != parent || setrlimit(RLIMIT_AS, &memory)) return 1;
#endif
    fz_context *ctx = fz_new_context(NULL, NULL, PAGE_STORE);
    if (!ctx) return 1;
    fz_document *doc = NULL;
    fz_display_list *list = NULL;
    fz_outline_iterator *iter = NULL;
    kl_epub_page_links links = {0};
    int failed = 0;
    fz_var(doc);
    fz_var(list);
    fz_var(iter);
    fz_var(links);
    fz_var(failed);
    fz_try(ctx) {
        if (epub) {
            list = kl_epub_display_list(ctx, argv[2], argv + 10, spread, v.width, v.height,
                                        epub_links ? &links : NULL);
            failed = render(ctx, NULL, list, v, epub_cover, epub_links ? &links : NULL);
        } else {
            fz_register_document_handlers(ctx);
            doc = fz_open_document(ctx, argv[2]);
            char format[32], *extension = strrchr(argv[2], '.');
            if (fz_lookup_metadata(ctx, doc, FZ_META_FORMAT, format, sizeof(format)) < 0 || !extension ||
                (!strcmp(extension, ".pdf") ? strncmp(format, "PDF ", 4) != 0 :
                 strcmp(extension, ".cbz") != 0 || strcmp(format, "zip") != 0))
                fz_throw(ctx, FZ_ERROR_FORMAT, "expected a PDF or a ZIP comic archive");
            if (fz_needs_password(ctx, doc)) fz_throw(ctx, FZ_ERROR_FORMAT, "document requires a password");
            int pages = fz_count_pages(ctx, doc);
            if (pages <= 0 || pages > PAGE_COUNT || (!info && v.page >= pages))
                fz_throw(ctx, FZ_ERROR_LIMIT, "invalid page count or index");
#ifdef KL_ANDROID_PAGES
            if (text) {
                if (strcmp(extension, ".pdf")) fz_throw(ctx, FZ_ERROR_FORMAT, "expected PDF");
                failed = search_pages(ctx, doc, pages);
            } else
#endif
            if (info) {
                printf("%d\n", pages);
                metadata(ctx, doc, FZ_META_INFO_TITLE);
                metadata(ctx, doc, FZ_META_INFO_AUTHOR);
            } else if (outline) {
                if (strcmp(extension, ".pdf")) fz_throw(ctx, FZ_ERROR_FORMAT, "expected a PDF outline");
                unsigned remaining = OUTLINE_ITEMS;
                iter = fz_new_outline_iterator(ctx, doc);
                if (iter) failed = write_outline_rows(ctx, doc, iter, pages, 0, &remaining) != 0;
            } else failed = render(ctx, doc, NULL, v, cover, NULL);
        }
    }
    fz_always(ctx) {
        kl_epub_drop_page_links(ctx, &links);
        fz_drop_outline_iterator(ctx, iter);
        fz_drop_display_list(ctx, list);
        fz_drop_document(ctx, doc);
    }
    fz_catch(ctx) {
        fprintf(stderr, "%s\n", fz_caught_message(ctx));
        failed = 1;
    }
    fz_drop_context(ctx);
    return failed || fflush(stdout) == EOF;
}
