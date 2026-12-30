#include "epub_document.h"
#include <stdlib.h>
#include <string.h>

/* Accept a consecutively numbered series 〔一〕 ... 〔九十九〕. Both
   brackets and the numeral must match, including on a shared definition. */
static size_t number_end(const char *s, size_t len, unsigned n) {
    static const char *const digits[] = {"", "一", "二", "三", "四", "五", "六", "七", "八", "九"};
    if (!n || n > 99 || len < 9 || memcmp(s, "〔", 3)) return 0;
    size_t p = 3;
    if (n >= 20) {
        if (memcmp(s + p, digits[n / 10], 3)) return 0;
        p += 3;
    }
    if (n >= 10) {
        if (memcmp(s + p, "十", 3)) return 0;
        p += 3;
    }
    if (n % 10) {
        if (p + 3 > len || memcmp(s + p, digits[n % 10], 3)) return 0;
        p += 3;
    }
    return p + 3 <= len && !memcmp(s + p, "〕", 3) ? p + 3 : 0;
}

static size_t skip_indent(const char *s, size_t at, size_t end) {
    while (at < end) {
        if (s[at] == ' ' || s[at] == '\t') ++at;
        else if (end - at >= 3 && !memcmp(s + at, "　", 3)) at += 3;
        else break;
    }
    return at;
}

static size_t section_endnotes(const kl_core_document *doc, size_t first_style, size_t stop,
                               size_t limit, kl_epub_endnote *refs, size_t capacity) {
    size_t count = 0, matched = 0;
    const char *s = doc->text;
    for (size_t i = first_style; i < stop; i++) {
        const kl_core_glyph_style_span *g = &doc->glyph_styles[i];
        if (!(g->flags & KL_CORE_GLYPH_RAISED) || g->end > limit) continue;
        size_t a = skip_indent(s, g->start, g->end);
        if (a + 3 > g->end || memcmp(s + a, "〔", 3)) continue;
        size_t bytes = number_end(s + a, g->end - a, count + 1);
        if (count >= capacity || !bytes || skip_indent(s, a + bytes, g->end) != g->end ||
            !kl_core_vertical_at(doc->vertical_rl, doc->flow_breaks, doc->flow_count, a)) return 0;
        refs[count++] = (kl_epub_endnote){.start = a, .end = a + bytes};
    }
    if (!count) return 0;
    /* Only small-type paragraph starts after the final reference qualify.
       Walk the style ranges once even for long, heavily annotated chapters. */
    size_t style = first_style, at = refs[count - 1].end;
    while (at < limit) {
        const char *nl = memchr(s + at, '\n', limit - at);
        if (!nl) break;
        at = skip_indent(s, (size_t)(nl - s) + 1, limit);
        if (limit - at < 9 || memcmp(s + at, "〔", 3)) continue;
        while (style < stop && doc->glyph_styles[style].end <= at) ++style;
        if (style == stop) break;
        const kl_core_glyph_style_span *g = &doc->glyph_styles[style];
        if (g->end > limit || g->start > at || !g->scale || g->scale >= 1000 || (g->flags & KL_CORE_GLYPH_RAISED)) continue;
        size_t target = at, first = matched;
        do {
            size_t bytes = number_end(s + at, g->end - at, matched + 1);
            if (!bytes || matched >= count) return 0;
            refs[matched++].target = target;
            at = skip_indent(s, at + bytes, g->end);
        } while (g->end - at >= 3 && !memcmp(s + at, "〔", 3));
        if (!kl_core_vertical_at(doc->vertical_rl, doc->flow_breaks, doc->flow_count, target) ||
            at >= limit || s[at] == '\n') return 0;
        for (size_t i = first; i < matched; i++) refs[i].target_end = at;
    }
    return matched == count ? count : 0;
}

size_t kl_epub_endnotes(const kl_core_document *doc, kl_epub_endnote **out) {
    kl_epub_endnote refs[99];
    size_t count = 0, first = 0;
    *out = NULL;
    if (!doc->vertical_rl || !doc->glyph_style_count) return 0;
    /* A single spine file can contain several essays, each restarting at one. */
    for (size_t i = 0; i <= doc->block_count; ++i) {
        if (i < doc->block_count && doc->blocks[i].kind != KL_CORE_BLOCK_HEADING) continue;
        size_t limit = i == doc->block_count ? doc->length : doc->blocks[i].start;
        size_t stop = first;
        while (stop < doc->glyph_style_count && doc->glyph_styles[stop].start < limit) ++stop;
        if (stop > first) count += section_endnotes(doc, first, stop, limit, refs + count, 99 - count);
        first = stop;
    }
    if (!count) return 0;
    /* Respect existing links, even if an explicit reference is nested in an anchor. */
    size_t ref = 0;
    for (size_t i = 0; i < doc->resource_count; i++) {
        const kl_core_document_resource *r = &doc->resources[i];
        if (r->kind != KL_CORE_RESOURCE_LINK && r->kind != KL_CORE_RESOURCE_NOTEREF) continue;
        while (ref < count && refs[ref].end <= r->start) ++ref;
        for (size_t j = ref; j < count && refs[j].start < r->end; ++j) refs[j].target = 0;
    }
    size_t kept = 0;
    for (size_t i = 0; i < count; ++i) if (refs[i].target) refs[kept++] = refs[i];
    count = kept;
    if (!count) return 0;
    *out = malloc(count * sizeof(**out));
    if (!*out) return 0;
    memcpy(*out, refs, count * sizeof(**out));
    return count;
}

int kl_epub_parse_document(kl_core_document *document, const char *html, size_t length,
                           const char *css, size_t css_length, const char *publisher, size_t publisher_length) {
    int result = kl_core_document_parse_epub(html, length, KL_CORE_TEXT_ORIGINAL, KL_CORE_EPUB_ORIGINAL_NONE,
                                       NULL, 0, document);
    return result ? result : kl_core_document_epub_stylesheet(document, html, length, css, css_length,
                                                         publisher, publisher_length);
}

char *kl_epub_readable_text(const char *html, size_t length, const char *css, size_t css_length,
                            size_t *text_length, kl_epub_image_span image, void *context) {
    kl_core_document document = {0};
    char *text = NULL;
    *text_length = 0;
    if (!kl_epub_parse_document(&document, html, length, css, css_length, NULL, 0)) {
        if (image) for (size_t i = 0; i < document.resource_count; i++) {
            const kl_core_document_resource *resource = &document.resources[i];
            if (resource->kind == KL_CORE_RESOURCE_IMAGE && resource->target &&
                resource->start < resource->end && resource->end <= document.length)
                image(context, resource->start, resource->end, resource->target);
        }
        text = document.text;
        *text_length = document.length;
        document.text = NULL;
    }
    kl_core_document_free(&document);
    return text;
}

void kl_epub_release_text(char *text) {
    free(text);
}

char *kl_epub_presentation_text(const char *html, size_t length, const char *css, size_t css_length,
                                const char *publisher, size_t publisher_length, size_t *text_length,
                                kl_epub_text_span span, void *context) {
    kl_core_document doc = {0};
    *text_length = 0;
    if (css_length > KL_EPUB_LAYOUT_CSS_LIMIT) css_length = 0;
    if (publisher_length > KL_EPUB_PUBLISHER_CSS_LIMIT) publisher_length = 0;
    if (kl_epub_parse_document(&doc, html, length, css, css_length, publisher, publisher_length)) {
        kl_core_document_free(&doc);
        return NULL;
    }
    for (size_t i = 0; i < doc.resource_count; i++) {
        const kl_core_document_resource *resource = &doc.resources[i];
        if (resource->start >= resource->end || resource->end > doc.length) continue;
        unsigned kind = resource->kind == KL_CORE_RESOURCE_IMAGE ? KL_EPUB_TEXT_IMAGE :
                        resource->kind == KL_CORE_RESOURCE_LINK ? KL_EPUB_TEXT_LINK : KL_EPUB_TEXT_REFERENCE;
        span(context, resource->start, resource->end, kind, resource->target);
    }
    for (size_t i = 0; i < doc.block_count; i++) {
        const kl_core_document_block *block = &doc.blocks[i];
        if (block->start >= block->end || block->end > doc.length) continue;
        if (block->kind == KL_CORE_BLOCK_HEADING || block->kind == KL_CORE_BLOCK_NOTE || block->id) {
            unsigned kind = block->kind == KL_CORE_BLOCK_HEADING ? KL_EPUB_TEXT_HEADING :
                            block->kind == KL_CORE_BLOCK_NOTE ? KL_EPUB_TEXT_NOTE : KL_EPUB_TEXT_BLOCK;
            span(context, block->start, block->end, kind, block->id);
        }
    }
    char *text = doc.text;
    *text_length = doc.length;
    doc.text = NULL;
    kl_core_document_free(&doc);
    return text;
}
