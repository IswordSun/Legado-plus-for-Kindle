#ifndef KINDLE_LEGADO_PHONE_READING_H
#define KINDLE_LEGADO_PHONE_READING_H

#include "reader/layout.h"
#include "ui/painter.h"

/* A single volatile chapter. Never hand these bytes to source scripts, the
   book importer or the sync engine. Reuse the reader's UTF-8 line breaker. */
enum { PHONE_CHAPTER_BYTES = 80 * 1024 };
typedef struct {
    char title[513], *body;
    kl_core_layout layout;
    int width, height;
    size_t page;
} phone_chapter;

static void phone_chapter_clear(phone_chapter *c) {
    if (c->body) {
        volatile char *s=c->body;
        for (size_t i=0;i<PHONE_CHAPTER_BYTES+1;++i) s[i]=0;
        free(c->body);
    }
    kl_core_layout_free(&c->layout);
    *c=(phone_chapter){0};
}

static int phone_chapter_turn(phone_chapter *c,int forward) {
    if (!c->layout.page_count) return 0;
    if (forward && c->page+1<c->layout.page_count) ++c->page;
    else if (!forward && c->page) --c->page;
    else return 0;
    return 1;
}

static int phone_chapter_paint(phone_chapter *c,painter *p,kl_core_ui_box area,int scale) {
    if (kl_core_font_size(p->font,kl_core_ui_text_size(scale,42))) return -1;
    int height=kl_core_font_height(p->font);
    if (!c->layout.page_count || area.w!=c->width || area.h!=c->height) {
        size_t anchor=c->layout.page_count ? c->layout.pages[c->page].start : 0;
        kl_core_layout_free(&c->layout);
        kl_core_layout_config config={
            .width=area.w,.height=area.h,.font_size=(int)kl_core_font_current_size(p->font),
            .line_height=height+kl_core_ui_unit(scale,14),.text_height=height,
            .paragraph_gap=kl_core_ui_unit(scale,10),.skip_blank_lines=1
        };
        if (kl_core_layout_build(c->body,strlen(c->body),&config,kl_core_font_advance,p->font,&c->layout)
            || !c->layout.page_count) return -1;
        c->page=kl_core_layout_page_at(&c->layout,anchor);
        c->width=area.w;
        c->height=area.h;
    }
    const kl_core_text_page *page=&c->layout.pages[c->page];
    for (size_t i=0;i<page->line_count;++i) {
        const kl_core_text_line *row=&c->layout.lines[page->first_line+i];
        char end=c->body[row->end];
        c->body[row->end]=0;
        int error=label(p,(kl_core_ui_box){area.x+row->x,area.y+row->y,area.w-row->x,height},
                        c->body+row->start,0,0);
        c->body[row->end]=end;
        if (error) return -1;
    }
    return 0;
}

#endif
