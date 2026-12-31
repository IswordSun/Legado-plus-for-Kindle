/* Host-only. Inspect the renderer's exact image boxes and chosen faces without
   adding tracing or book content logging to the device build. */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <time.h>
#include "../../native/core/reader/reader.c"
#include "epub.h"

#ifdef NDEBUG
#error "The vertical EPUB audit requires assertions"
#endif

static void wait_reply(kl_worker *worker) {
    const struct timespec delay = {0, 10000000};
    for (int i = 0; i < 3000; ++i) {
        int status = kl_worker_poll(worker);
        if (status == 1) return;
        assert(status == 0);
        nanosleep(&delay, NULL);
    }
    kl_worker_close(worker);
    fprintf(stderr, "Timed out waiting for the local worker\n");
    exit(1);
}

static size_t missing_glyphs;

static void check_glyphs(kl_core_reader *r, const kl_core_text_line *line, size_t index) {
    kl_core_font *base = kl_core_reader_line_font(r, line);
    assert(base);
    for (size_t pos = line->start; pos < line->end;) {
        uint32_t cp;
        size_t at = pos;
        assert(!kl_core_utf8_next(r->text, line->end, &pos, &cp));
        if (cp <= ' ' || kl_core_epub_soft_wrap_at(r->epub_soft_wraps, at)) continue;
        kl_core_font *font = glyph_face(r, base, glyph_style_at(r, at), cp);
        assert(font);
        int rotate = 0;
        uint32_t form = !sideways(cp) ? vertical_form(font, cp, &rotate) : cp;
        if (!kl_core_font_has_glyph(font, form) && ++missing_glyphs <= 12) {
            fprintf(stderr, "Missing U+%04X at spine %zu page %zu byte %zu\n", cp, index, r->page+1, at);
        }
    }
}

static void trace_image(FILE *images, size_t index, const kl_core_document *document,
                        kl_core_reader *r, const kl_core_text_line *line) {
    assert(line->image <= r->image_count);
    const kl_core_layout_image *im = &r->images[line->image-1];
    int x, y, w, h;
    image_box(r, line, im, &x, &y, &w, &h);
    assert(im->pixels && w > 0 && h > 0 && x >= 0 && y >= 0 && x+w <= r->width && y+h <= r->height);
    for (size_t i = 0; i < document->resource_count; ++i) {
        const kl_core_document_resource *res = &document->resources[i];
        if (res->start != im->start || res->end != im->end) continue;
        assert(res->target);
        fprintf(images, "%zu\t%zu\t%s\t%d\t%d\t%d\t%d\t%d\t%d\t-\n",
                index, r->page+1, res->target, x, y, w, h, im->pixel_width, im->pixel_height);
        return;
    }
    assert(0 && "Image has no matching source reference");
}

static void trace_pages(FILE *lines, FILE *images, size_t index, const kl_core_document *document,
                        kl_core_reader *r, uint8_t *canvas, int check_fonts) {
    assert(r->layout.page_count && !r->page);
    for (size_t k = 0; k < r->layout.page_count; ++k) {
        const kl_core_text_page *page = &r->layout.pages[k];
        if (k) {
            assert(r->layout.pages[k-1].next == page->start);
            assert(kl_core_reader_turn(r, 1) == 1 && r->page == k && r->anchor == page->start);
        }
        assert(!kl_core_reader_render_body(r, canvas, r->width));
        size_t size = (size_t)r->width * r->height, first = 0;
        while (first < size && canvas[first] >= 185) ++first;
        assert(first < size);
        for (size_t i = page->first_line; i < page->first_line+page->line_count; ++i) {
            const kl_core_text_line *line = &r->layout.lines[i];
            assert(line->start <= line->end && line->end <= r->length);
            if (line->start == line->end) continue;
            /* Column starts can have a non-zero paragraph inset. Only a
               fragment after an inline picture continues the same column. */
            fprintf(lines, "%zu\t%zu\t%zu\t%zu\t%d\t%.*s\n", index, k+1, line->start, line->end,
                    line->inline_continuation, (int)(line->end-line->start), r->text+line->start);
            if (line->image) trace_image(images, index, document, r, line);
            else {
                /* The cover may be a horizontal, image-only document. */
                assert(kl_core_reader_vertical(r));
                if (check_fonts) check_glyphs(r, line, index);
            }
        }
    }
}

int main(int argc, char **argv) {
    assert(argc == 9);
    const char *program = argv[1], *font = argv[2];
    const char *state = argv[4];
    int check_fonts = atoi(argv[3]);
    kl_core_reader_style style;
    int width = atoi(argv[5]), height = atoi(argv[6]);
    assert(width >= 600 && width <= 2648 && height >= 600 && height <= 2648);
    kl_core_reader_style_default(&style, font, (unsigned)atoi(argv[8]));
    style.ppi = (unsigned)atoi(argv[7]);
    assert(style.ppi);
    style.top_margin = style.bottom_margin = style.margin = 53;
    style.paragraph_spacing = 15;
    assert(kl_core_reader_style_valid(&style));
    kl_worker worker = {0};
    kl_book book = {0};
    assert(!kl_book_open(&book, "manifest.json"));
    assert(!kl_book_request_toc(&book, 0, 0, &worker, program, state));
    wait_reply(&worker);
    assert(!kl_book_take_toc(&book, &worker) && book.count);
    kl_worker_close(&worker);
    uint8_t *canvas = malloc((size_t)width * height);
    FILE *lines = fopen("trace.tsv", "w"), *images = fopen("images.tsv", "w");
    FILE *anchors = fopen("anchors.tsv", "w");
    FILE *endnotes = fopen("endnotes.tsv", "w");
    assert(canvas && lines && images && anchors && endnotes);
    for (size_t i = 0; i < book.count; ++i) {
        assert(!kl_book_request(&book, i, KL_CONTENT_READ, &worker, program, state, 1));
        wait_reply(&worker);
        size_t length;
        char *html = kl_book_take_content(&worker, &length);
        kl_epub epub = {0};
        kl_book_notes notes = {0};
        kl_core_reader reader = {0};
        assert(html && !kl_epub_load(&epub, &worker, html, length, book.chapters[i].name));
        free(html);
        kl_book_take_epub_notes(&worker, &epub.document, &notes);
        assert(!kl_epub_open(&epub, &notes, &reader, &style, width, height, font));
        for (size_t n = 0; n < epub.endnote_count; n++) {
            const kl_epub_endnote *ref = &epub.endnotes[n];
            fprintf(endnotes, "%zu\t%u\t%u\t%u\t%u\n", i, ref->start, ref->end, ref->target, ref->target_end);
        }
        fprintf(anchors, "%zu\t%zu\t%016llx\n", i, reader.length,
                (unsigned long long)reader.document_hash);
        trace_pages(lines, images, i, &epub.document, &reader, canvas, check_fonts);
        kl_core_reader_close(&reader);
        kl_book_notes_close(&notes);
        kl_epub_close(&epub);
        kl_worker_close(&worker);
    }
    assert(!fclose(lines) && !fclose(images) && !fclose(anchors));
    assert(!fclose(endnotes));
    free(canvas);
    kl_book_close(&book);
    if (missing_glyphs) {
        fprintf(stderr, "%zu missing glyph occurrences\n", missing_glyphs);
        return 1;
    }
    return 0;
}
