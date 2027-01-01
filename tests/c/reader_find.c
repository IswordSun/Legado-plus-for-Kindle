#include "reading/reader_find.h"
#include "reader_script.h"
#include "reader_chrome.h"
#include "reading/annotations.h"
#include "epub.h"
#include "epub_document.h"
#include "text_projection.h"
#include "ui/text_keyboard.h"
#include "ui/clipboard.h"
#include <assert.h>
#include <signal.h>
#include <sys/resource.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void test_keyboard(kl_core_font *font, int w, int h);
void test_themes(const char *font, const char *path, int w, int h, unsigned ppi);

static void lookup(kl_find *find, painter *p, const kl_book *book, const kl_core_reader *reader,
                   int text, const char *query, size_t count) {
    kl_find_open(find, text);
    assert(kl_core_text_input_set(&find->input, query) >= 0);
    kl_core_text_keyboard_layout kb;
    assert(!kl_core_text_keyboard_geometry(&find->input, p->w, p->h, &kb));
    assert(!kl_find_draw(find, p, book, reader));
    assert(kl_find_event(find, book, reader, p->w, p->h, kb.submit.x + 1, kb.submit.y + 1,
                         0, 0, NULL) == KL_FIND_REDRAW);
    assert(find->active && find->submitted && !find->keyboard && find->count == count);
    assert(!kl_find_draw(find, p, book, reader));
}

static void section_pagination(void) {
    kl_toc_entry toc[] = {
        {.chapter = 0, .chapter_number = 1},
        {.chapter = 0, .chapter_number = 2, .offset = 12},
        {.chapter = 3, .chapter_number = 3},
    };
    kl_book b = {.navigation = toc, .navigation_count = 3, .count = 4, .linear_count = 4};
    kl_chapter_span span = kl_book_span(&b, 0, kl_book_toc_at(&b, 0, 11), 11, 40);
    assert(span.first == 0 && span.limit == 1 && span.start == 0 && span.end == 12);
    for (size_t i = 0; i < 3; ++i) {
        span = kl_book_span(&b, i, kl_book_toc_at(&b, i, 12), 12, 40);
        assert(span.entry == 1 && span.first == 0 && span.limit == 3 && span.end == 40);
        assert(span.start == (i ? 0 : 12));
    }
    span = kl_book_span(&b, 3, kl_book_toc_at(&b, 3, 0), 0, 40);
    assert(span.first == 3 && span.limit == 4);
    char label[128];
    kl_page_progress pages = kl_reader_section_pages(0, 2, 25, 2);
    assert(pages.first == 1 && pages.last == 1 && pages.total == 23);
    pages = kl_reader_section_pages(3, 0, 25, 2);
    kl_reader_progress_text(label, 2, 3, pages, (kl_page_progress){0}, 0);
    assert(!strcmp(label, "2/3 章 · 2/23 页"));
    assert(kl_reader_section_pages(3, 21, 25, 2).last == 23);
    assert(!kl_reader_section_pages(0, 1, 25, 2).total);
    kl_reader_progress_text(label, 2, 3, (kl_page_progress){.notice = "计算页码…"}, (kl_page_progress){0}, 0);
    assert(!strcmp(label, "2/3 章 · 计算页码…"));
}

static void exercise(kl_core_font *font, int width, int height) {
    section_pagination();
    painter p = {calloc(width, height), width, height, width, font};
    assert(p.c);
    kl_toc_entry tree[] = {
        {.name = "上卷", .chapter = SIZE_MAX, .collapsed = 1, .subtree_end = 3},
        {.name = "第 2 部 起航", .depth = 1, .chapter = 0, .chapter_number = 1},
        {.name = "歸途", .display_name = "归途", .depth = 1, .chapter = 0, .chapter_number = 2, .fragment = "part2"},
        {.name = "The End", .chapter = 1, .chapter_number = 3}
    };
    kl_book book = {.navigation = tree, .navigation_count = 4, .count = 2};
    kl_core_layout_marker notes[] = {{.start = 3, .end = 6}};
    kl_core_layout_image image[] = {{.start = 9, .end = 12}};
    const char *body = "ABCABCabcABC航海归途。";
    kl_core_text_page pages[] = {{.start = 0, .line_count = 1}, {.start = 12, .line_count = 1}};
    kl_core_reader reader = {.width = width, .height = height, .text = body, .length = strlen(body),
        .layout = {.pages = pages, .page_count = 2}, .markers = notes, .marker_count = 1,
        .images = image, .image_count = 1};
    kl_find f = {0};
    lookup(&f, &p, &book, &reader, 0, " 2 ", 2);
    assert(f.result[0] == 2 && f.result[1] == 1);
    lookup(&f, &p, &book, NULL, 0, "归途", 1);
    assert(f.result[0] == 2 && tree[0].collapsed && !strcmp(tree[2].fragment, "part2"));
    lookup(&f, &p, &book, &reader, 0, "the end", 1);
    assert(f.result[0] == 3);
    lookup(&f, &p, &book, NULL, 0, "上卷", 0);
    lookup(&f, &p, &book, &reader, 1, "AbC", 2);
    assert(f.result[0] == 0 && f.result[1] == 6);
    lookup(&f, &p, &book, &reader, 1, "abcabc", 0);
    lookup(&f, &p, &book, &reader, 1, "航海", 1);
    assert(f.result[0] == 12 && f.bytes == 6 && !reader.anchor);
    int short_edge = width < height ? width : height;
    size_t hit;
    assert(kl_find_event(&f, &book, &reader, width, height, width / 2, kl_core_ui_unit(short_edge, 378),
                         0, 0, &hit) == KL_FIND_OPEN);
    assert(hit == 12 && f.match_end == 18 && !f.active);
    // Multiple directory rows share one file. A chapter lookup must stop at
    // the next anchor, including after switching between search scopes.
    tree[2].offset = 6;
    book.linear_count = 2;
    for (size_t slot = 0; slot < 2; ++slot) {
        reader.anchor = slot * 6;
        kl_find_open(&f, KL_FIND_CHAPTER);
        f.document = 1;
        assert(kl_core_text_input_set(&f.input, "abc") >= 0);
        kl_core_text_keyboard_layout kb;
        assert(!kl_core_text_keyboard_geometry(&f.input, width, height, &kb));
        assert(kl_find_event(&f, &book, &reader, width, height, kb.submit.x+1, kb.submit.y+1,
                             0, 0, NULL) == KL_FIND_REDRAW);
        assert(!f.scan.running && f.count == 1 && f.result[0] == reader.anchor);
        assert(!kl_find_draw(&f, &p, &book, &reader));
    }
    // The second section continues in the following file. Validate the result
    // list at this screen size without letting a changed TOC start a worker.
    tree[3].chapter = 2;
    book.count = book.linear_count = 3;
    book.navigation_chapter_count = 3;
    kl_find_open(&f, KL_FIND_CHAPTER);
    f.document = 1;
    kl_core_text_keyboard_layout submit;
    assert(!kl_core_text_keyboard_geometry(&f.input, width, height, &submit));
    assert(kl_find_event(&f, &book, &reader, width, height, submit.submit.x+1, submit.submit.y+1,
                         0, 0, NULL) == KL_FIND_REDRAW);
    assert(f.scan.running && f.scan.first == 0 && f.scan.limit == 2 && f.scan.entry == 2);
    assert(!kl_find_draw(&f, &p, &book, &reader));
    f.scan.hits = calloc(1, sizeof(*f.scan.hits));
    assert(f.scan.hits);
    f.count = f.scan.capacity = f.scan.total = 1;
    f.scan.hits[0] = (kl_find_hit){.chapter=1, .end=3, .snippet="abc"};
    assert(!kl_find_draw(&f, &p, &book, &reader));
    book.toc_hash++;
    assert(kl_find_poll(&f,&book,NULL,NULL,0) == 1 && !f.scan.running && f.notice);
    kl_find_clear_scan(&f);
    reader.anchor = 0;
    reader.text = "ABCABCabcABC燈塔歸途";
    reader.length = strlen(reader.text);
    lookup(&f, &p, &book, &reader, 1, "灯塔归途", 0);
    kl_set_simplified(1);
    lookup(&f, &p, &book, &reader, 1, "灯塔归途", 1);
    assert(f.result[0] == 12 && f.end[0] == reader.length);
    lookup(&f, &p, &book, NULL, 0, "歸途", 1);
    kl_set_simplified(0);
    kl_chapter chapters[] = {{.name = "甲"}, {.name = "乙"}};
    book = (kl_book){.chapters = chapters, .count = 2};
    lookup(&f, &p, &book, NULL, 0, "2", 1);
    assert(f.result[0] == 1);
    book.linear_count = book.count;
    lookup(&f, &p, &book, &reader, KL_FIND_BOOK, "归途", 0);
    assert(f.scan.running);
    assert(kl_find_event(&f, &book, &reader, width, height, -1, -1, 0, 1, NULL) == KL_FIND_CANCEL);
    assert(!f.scan.running && !f.active);
    kl_core_text_input query;
    assert(!kl_core_text_input_init(&query, "aa"));
    kl_find_from_selection(&f, &book, &reader, &query);
    assert(f.scan.running && !f.keyboard && f.submitted);
    f.count = f.rows + 2;
    f.scan.hits = calloc(f.count, sizeof(*f.scan.hits));
    assert(f.scan.hits);
    f.scan.scanned = 1;
    f.scan.hits[f.rows].chapter = 1;
    assert(kl_find_select(&f, f.rows) && f.page == 1 && !f.active && !f.scan.running);
    assert(!kl_find_select(&f, f.count) && f.selected.chapter == 1);
    book.toc_hash++;
    assert(!kl_find_resume(&f, &book, &reader));
    book.toc_hash--;
    assert(kl_find_resume(&f, &book, &reader) && f.scan.running && f.page == 1);
    assert(!kl_find_draw(&f, &p, &book, &reader));
    assert(kl_find_event(&f, &book, &reader, width, height, -1, -1, 0, 1, NULL) == KL_FIND_CANCEL);
    assert(f.scan.current == f.rows + 1 && f.scan.hits && !f.scan.running);
    kl_find_clear_scan(&f);
    char repeated[302];
    memset(repeated, 'a', 301);
    repeated[301] = 0;
    reader.text = repeated;
    reader.length = 301;
    reader.image_count = reader.marker_count = 0;
    lookup(&f, &p, &book, &reader, 1, "aa", 300);
    assert(kl_find_event(&f, &book, &reader, width, height, -1, -1, 1, 0, NULL) == KL_FIND_REDRAW);
    assert(f.page == 1 && f.result[0] == f.rows);
    assert(kl_find_event(&f, &book, &reader, width, height, -1, -1, -1, 0, NULL) == KL_FIND_REDRAW);
    assert(!f.page && !f.result[0]);
    assert(kl_find_event(&f, &book, &reader, width, height, -1, -1, 0, 1, NULL) == KL_FIND_CANCEL);
    assert(!f.active && !reader.anchor);
    for (int i = 0; i < 4; i++) {
        kl_menu_action actions[] = {KL_MENU_DIRECTORY, KL_MENU_FIND, KL_MENU_TYPE, KL_MENU_DEVICE};
        assert(kl_reader_menu_hit(&reader, width * (2*i+1) / 8, height - kl_core_ui_unit(width, 75),
                                  1, KL_OFFLINE_AVAILABLE) == actions[i]);
    }
    free(p.c);
}

/* Compare the whole antialiased mask, including the edges on gray cards. */
static void menu_text_contrast(kl_core_font *font) {
    enum { W = 216, H = 56 };
    uint8_t actual[W * H], reference[W * H];
    painter p = {actual, W, H, W, font};
    kl_core_ui_box box = {0, 0, W, H};
    const struct { const char *text; uint8_t size, shade, expected; } samples[] = {
        {"本地", 12, 28, 0}, {"书架", 24, 0, 0}, {"设置", 24, 22, 0},
        {"上次阅读", 24, 81, 0}, {"管理", 24, 145, 0}, {"继续阅读", 24, 255, 255}
    };
    for (size_t i = 0; i < sizeof(samples) / sizeof(*samples); i++) {
        const char *text = samples[i].text;
        uint8_t ink = samples[i].expected;
        assert(!kl_core_font_size(font, samples[i].size));
        int baseline = (H - kl_core_font_height(font)) / 2 + kl_core_font_ascender(font);
        memset(actual, ink ? 27 : 245, sizeof(actual));
        memcpy(reference, actual, sizeof(actual));
        assert(!label(&p, box, text, 0, samples[i].shade));
        size_t at = 0, len = strlen(text);
        int x = 0;
        while (at < len) {
            uint32_t cp;
            assert(!kl_core_utf8_next(text, len, &at, &cp));
            int step = kl_core_font_draw_gray(font, cp, reference, W, H, W, x, baseline, ink);
            assert(step > 0);
            x += step;
        }
        assert(!memcmp(actual, reference, sizeof(actual)));
        /* At 12 px a glyph can consist entirely of partially covered pixels. */
        if (samples[i].size >= 24) assert(memchr(actual, ink, sizeof(actual)));
    }
}

static void svg_cover(const kl_worker *worker, const kl_core_reader_style *style, const char *font, int w, int h) {
    const char *samples[] = {
        "<body><svg width='100%' height='100%'><image href='strip.bmp'/></svg></body>",
        "<body style='writing-mode:vertical-rl'><svg height='100%' width='100%'><g><image xlink:href='strip.bmp'/></g></svg></body>",
        "<body><svg width='100%' height='32'><image href='strip.bmp'/></svg></body>",
        "<body><svg width='100%' height='100%'><image href='strip.bmp'/></svg><p>题注</p></body>",
        "<body><svg width='100%' height='100%'><image href='strip.bmp'/><image href='strip.bmp'/></svg></body>",
    };
    for (size_t i=0; i<sizeof(samples)/sizeof(*samples); ++i) {
        kl_epub e={0};
        assert(!kl_epub_load(&e,worker,samples[i],strlen(samples[i]),NULL));
        assert(e.document.viewport_svg==(i<2));
        assert(e.image_count && !!(e.images[0].flags&KL_CORE_IMAGE_FULL_PAGE)==(i<2));
        if (i<2) {
            kl_core_reader reader={0};
            kl_book_notes notes={0};
            assert(!kl_epub_open(&e,&notes,&reader,style,w,h,font));
            assert(reader.layout.page_count==1 && !kl_core_reader_vertical(&reader));
            int width=0,height=0;
            assert(kl_core_reader_picture_at(&reader,w/2,h/2,&width,&height)==1);
            assert(abs(height-h)<=6 && abs(width-h*42/205)<=1);
            assert(!kl_core_reader_picture_at(&reader,0,h/2,NULL,NULL));
            kl_core_reader_close(&reader);
        }
        kl_epub_close(&e);
    }
}

static void vertical_plate(const kl_worker *worker,const kl_core_reader_style *style,const char *font,int w,int h) {
    const char *html="<body style='writing-mode:vertical-rl'><p>前文</p>"
        "<p style='padding-top:2em'><img src='strip.bmp' style='width:14em'/></p><p>後文</p></body>";
    kl_epub e={0};
    assert(!kl_epub_load(&e,worker,html,strlen(html),NULL));
    kl_core_reader reader={0};
    kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&reader,style,w,h,font));
    int em=kl_core_reader_text_pixels(&reader);
    int available=h-reader.top-reader.bottom;
    int inset=2*em<available/4?2*em:available/4;
    int found=0;
    for(size_t i=0;i<reader.layout.line_count;i++){
        const kl_core_text_line *line=&reader.layout.lines[i];
        if(!line->image)continue;
        assert(line->x>=inset && line->x+line->width<=available);
        assert(abs(line->width*42/205-line->height)<=1);
        assert(line->width==available-inset);
        found++;
    }
    assert(found==1);
    kl_core_reader_close(&reader);
    kl_epub_close(&e);
}

static void vertical_image_axes(const kl_core_reader_style *style, const char *font, int w, int h) {
    // A 42 x 205 publisher's glyph strip, stored as a 24-bit BMP with padded rows.
    uint8_t bmp[54 + 128 * 205] = {'B','M', [2]=sizeof(bmp)&255, [3]=sizeof(bmp)>>8, [10]=54,
                                   [14]=40, [18]=42, [22]=205, [26]=1, [28]=24};
    char path[] = "/tmp/kl-strip-XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0 && write(fd,bmp,sizeof(bmp)) == sizeof(bmp));
    assert(!close(fd));
    char json[256];
    int length = snprintf(json,sizeof(json),
        "{\"result\":{\"images\":[{\"target\":\"strip.bmp\",\"file\":\"%s\"}]}}",path);
    assert(length > 0 && (size_t)length < sizeof(json));
    kl_worker worker = {.reply=json,.length=(size_t)length};
    svg_cover(&worker,style,font,w,h);
    vertical_plate(&worker,style,font,w,h);
    const char *html = "<body style='writing-mode:vertical-rl'>"
        "<p>甲<img src='strip.bmp' style='width:1em;height:auto'/>乙</p>"
        "<p>丙<img src='strip.bmp' style='height:1em;width:auto'/>丁</p>"
        "<p><span style='font-size:.75em'>夾批<span><img src='strip.bmp' style='width:1em'/></span></span></p>"
        "<p><span style='font-size:.75em'><img src='strip.bmp' style='font-size:.8em;height:1em'/></span></p>"
        "<p>末列<img src='strip.bmp' style='width:1em'/></p></body>";
    kl_epub e = {0};
    int result = kl_epub_load(&e,&worker,html,strlen(html),NULL);
    assert(!unlink(path));
    assert(!result && e.document.vertical_rl && e.image_count == 5);
    assert(e.document.resources[2].sizing.width == -750 && e.document.resources[3].sizing.height == -600);
    assert(e.document.resources[4].sizing.width == -1000);
    // A one-pixel final stroke disappears under top-left point sampling.
    // The same strip occurs at five scales, including very narrow columns.
    uint8_t *strip=e.images[0].pixels;
    memset(strip,255,42*205);
    for(int row=0;row<205;row++)strip[row*42+41]=0;
    memset(strip+204*42,0,42);
    kl_core_reader reader = {0};
    kl_book_notes notes = {0};
    assert(!kl_epub_open(&e,&notes,&reader,style,w,h,font));
    int em = (int)kl_core_reader_text_pixels(&reader);
    int found = 0;
    assert(reader.layout.page_count == 1);
    uint8_t *canvas=malloc((size_t)w*h);
    assert(canvas && !kl_core_reader_render_body(&reader,canvas,w));
    for (size_t i=0; i<reader.layout.pages[0].line_count; i++) {
        const kl_core_text_line *line = &reader.layout.lines[i];
        if (!line->image) continue;
        int x=reader.margin+line->x, y=reader.top+line->y+line->image_y;
        int bw=line->width, bh=line->height, iw=0, ih=0;
        kl_core_reader_screen_box(&reader,&x,&y,&bw,&bh);
        assert(x>=0 && y>=0 && x+bw<=w && y+bh<=h);
        assert(kl_core_reader_picture_at(&reader,x+bw/2,y+bh/2,&iw,&ih) == line->image);
        if (line->inline_continuation) {
            const kl_core_text_line *text=line-1;
            int center=reader.width-reader.margin-text->y-text->height/2;
            assert(abs(2*x+bw-2*center)<=1);
            assert(kl_core_reader_picture_at(&reader,x-1,y+bh/2,NULL,NULL)==0);
            assert(kl_core_reader_picture_at(&reader,x+bw,y+bh/2,NULL,NULL)==0);
        }
        int narrow = found==1 || found==3;
        int size = found==2 ? em*750/1000 : found==3 ? em*600/1000 : em;
        assert(iw==(narrow ? size*42/205 : size));
        assert(ih==(narrow ? size : size*205/42));
        assert(iw==bw && ih==bh);
        int right=0,bottom=0;
        // Measure the top and left edges to exclude the crossing stroke.
        assert(iw>1 && ih>1);
        for(int col=0;col<iw;col++)right+=255-canvas[y*w+x+col];
        for(int row=0;row<ih;row++)bottom+=255-canvas[(y+row)*w+x];
        assert(abs(right-(255*iw+21)/42)<=1 && abs(bottom-(255*ih+102)/205)<=1);
        found++;
    }
    assert(found==5);
    free(canvas);
    kl_core_reader_close(&reader);
    kl_epub_close(&e);
}

static void vertical_style_budget(void) {
    // A single descendant rule must not make every simple selector traverse
    // the long ancestor class names on every tag late in the chapter.
    char css[4096]="body{writing-mode:vertical-rl} .gloss img{width:1em} .gloss{font-size:.75em}";
    for(int i=0;i<24;i++){
        char rule[64];
        snprintf(rule,sizeof(rule)," .other%d{font-size:.8em}",i);
        strcat(css,rule);
    }
    char html[65536]="<body class='";
    for(int i=0;i<80;i++)strcat(html,"edition-");
    strcat(html,"'><p>");
    for(int i=0;i<550;i++)strcat(html,"甲<span class='gloss'><img src='seal.gif'/>評</span>");
    strcat(html,"<img src='other.gif'/></p></body>");
    kl_core_document d={0};
    assert(!kl_epub_parse_document(&d,html,strlen(html),"",0,css,strlen(css)));
    assert(d.vertical_rl&&!(d.warnings&KL_CORE_DOC_STYLE_BUDGET)&&d.resource_count==551);
    for(size_t i=0;i<550;i++)assert(d.resources[i].sizing.width==-750);
    assert(!d.resources[550].sizing.width);
    kl_core_document_free(&d);
}

static void vertical_comments(const kl_core_reader_style *style,const char *font,int w,int h) {
    char html[32768]="<body style='writing-mode:vertical-rl'>";
    const char *samples[]={"◇又伏下千里伏綫。","◇「女兒」稱妙！","◇「方將不化，惡知已化哉！」","◇𠮷字妙。"};
    for(int n=0;n<80;n++){
        strcat(html,"<p style='padding-top:1em'>");
        for(int j=0;j<n;j++)strcat(html,"木");
        strcat(html,"<span style='font-size:.75em'>前批。");
        strcat(html,samples[n%4]);
        strcat(html,"</span>春</p>");
    }
    strcat(html,"</body>");
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    kl_core_reader r={0};
    kl_book_notes notes={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    size_t found=0;
    const char *p=r.text;
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *line=&r.layout.lines[i];
        const char *mark=strstr(p,"◇");
        if(!mark)break;
        size_t at=mark-r.text;
        if(at>=line->end)continue;
        size_t keep=strlen(found%4==2?"◇「方":samples[found%4]);
        assert(at>=line->start && at+keep<=line->end);
        p=mark+keep;
        found++;
    }
    assert(found==80);
    kl_core_reader_close(&r);
    kl_epub_close(&e);
}

static void vertical_seals(const kl_core_reader_style *style,const char *font,int w,int h) {
    char html[24576]="<body style='writing-mode:vertical-rl'>";
    for(int i=0;i<=70;i++){
        strcat(html,i?"<p>":"<h2>回目");
        for(int j=0;j<i;j++)strcat(html,"木");
        strcat(html,"<span style='font-size:.75em'><img src='mark' style='width:1em'/>"
                    "<img src='mark' style='width:1em'/>評語點睛。　</span>");
        strcat(html,i?"</p>":"</h2>");
    }
    strcat(html,"</body>");
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.resource_count==142);
    uint8_t pixels[32*32]={0};
    for(size_t i=0;i<e.document.resource_count;i++){
        const kl_core_document_resource *res=&e.document.resources[i];
        e.images[i]=(kl_core_layout_image){.start=res->start,.end=res->end,.width=32,.height=32,
            .pixel_width=32,.pixel_height=32,.pixels=pixels,.sizing={.height=-750}};
    }
    e.image_count=142;
    kl_core_reader r={0};kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    size_t pairs=0;
    for(size_t k=0;k<r.layout.page_count;k++){
        const kl_core_text_page *page=&r.layout.pages[k];
        for(size_t i=0;i<page->line_count;i++){
            const kl_core_text_line *line=&r.layout.lines[page->first_line+i];
            if(!(line->image&1))continue;
            assert(i+2<page->line_count&&line[1].image==line->image+1&&!line[2].image);
            assert(line->y==line[1].y&&line->y==line[2].y&&line[2].inline_continuation);
            for(int j=0;j<2;j++)
                assert(abs(2*line[j].image_y+line[j].height-2*(line[2].height/2))<=1);
            assert(line[2].end-line[2].start>=strlen("評語點睛。"));
            assert(!strncmp(r.text+line[2].start,"評語點睛。",strlen("評語點睛。")));
            if(!pairs)assert(line->inline_continuation&&line[2].heading);
            pairs++;
        }
    }
    assert(pairs==71);
    kl_core_reader_close(&r);
    kl_epub_close(&e);
}

static void vertical_title_seals(const kl_core_reader_style *style,const char *font,int w,int h) {
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    char html[16384]="<body style='writing-mode:vertical-rl'>";
    /* Sweep the space left before the clause, including exact fit and
       cases where only the seals or the final few letters would wrap. */
    for(int n=1;n<=55;n++){
        strcat(html,"<h2>");
        for(int j=0;j<n;j++)strcat(html,"木");
        strcat(html,"　秋月<span style='font-size:.75em;color:maroon'>"
                    "<img src='mark' alt='圖章　長說明' style='width:1em'/>"
                    "<img src='mark' alt='側批' style='width:1em'/>妙！</span>歸人</h2>");
    }
    strcat(html,"</body>");
    kl_epub e={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.resource_count==110);
    uint8_t pixels[32*32]={0};
    for(size_t i=0;i<e.document.resource_count;i++){
        const kl_core_document_resource *res=&e.document.resources[i];
        e.images[i]=(kl_core_layout_image){.start=res->start,.end=res->end,.width=32,.height=32,
            .pixel_width=32,.pixel_height=32,.pixels=pixels,.sizing={.height=-750}};
    }
    e.image_count=e.document.resource_count;
    kl_core_reader r={0};kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    int pairs=0;
    for(size_t k=0;k<r.layout.page_count;k++){
        const kl_core_text_page *page=&r.layout.pages[k];
        for(size_t i=0;i<page->line_count;i++){
            const kl_core_text_line *line=&r.layout.lines[page->first_line+i];
            if(!(line->image&1))continue;
            assert(i>0&&i+2<page->line_count&&line[1].image==line->image+1);
            assert(line[-1].y==line->y&&line[1].y==line->y&&line[2].y==line->y);
            for(int j=0;j<2;j++)
                assert(abs(2*line[j].image_y+line[j].height-2*(line[2].height/2))<=1);
            assert(line[-1].end>=line[-1].start+6&&!memcmp(r.text+line[-1].end-6,"秋月",6));
            assert(line[2].end>=line[2].start+12&&!memcmp(r.text+line[2].start,"妙！歸人",12));
            pairs++;
        }
    }
    assert(pairs==55);
    kl_core_reader_close(&r);kl_epub_close(&e);
}

static void vertical_quoted_glyphs(const kl_core_reader_style *style,const char *font,int w,int h,
                                  const char *left,const char *right) {
    char html[16384]="<body style='writing-mode:vertical-rl'>";
    for(int i=0;i<70;i++){
        strcat(html,"<p>");
        for(int j=0;j<i;j++)strcat(html,"木");
        strcat(html,left);
        strcat(html,"<img src='mark' style='height:1em'/>");
        strcat(html,right);
        strcat(html,"校改。</p>");
    }
    strcat(html,"</body>");
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.resource_count==70);
    uint8_t pixels[32*32]={0};
    for(size_t i=0;i<e.document.resource_count;i++){
        const kl_core_document_resource *res=&e.document.resources[i];
        e.images[i]=(kl_core_layout_image){.start=res->start,.end=res->end,.width=32,.height=32,
            .pixel_width=32,.pixel_height=32,.pixels=pixels,.sizing={.height=-1000}};
    }
    e.image_count=70;
    kl_core_reader r={0};kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    size_t count=0;
    for(size_t k=0;k<r.layout.page_count;k++){
        const kl_core_text_page *page=&r.layout.pages[k];
        for(size_t i=0;i<page->line_count;i++){
            const kl_core_text_line *line=&r.layout.lines[page->first_line+i];
            if(!line->image)continue;
            assert(i&&i+1<page->line_count&&line->inline_continuation&&line[1].inline_continuation);
            assert(line[-1].y==line->y&&line->y==line[1].y);
            assert(line[-1].end-line[-1].start>=strlen(left));
            assert(!memcmp(r.text+line[-1].end-strlen(left),left,strlen(left)));
            assert(line[1].end-line[1].start>=strlen(right));
            assert(!memcmp(r.text+line[1].start,right,strlen(right)));
            count++;
        }
    }
    assert(count==70);
    kl_core_reader_close(&r);
    kl_epub_close(&e);
}

static void vertical_superscripts(const kl_core_reader_style *style,const char *font,int w,int h) {
    // Move a short reference through every possible position at the column edge.
    char html[16384]="<body style='writing-mode:vertical-rl'>";
    for(int i=0;i<70;i++){
        strcat(html,"<p>");
        for(int j=0;j<i;j++)strcat(html,"木");
        strcat(html,"娘<sup style='font-size:.625em'>〔三〕</sup>，方知。</p>");
    }
    strcat(html,"<p>〔三〕注釋</p></body>");
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    kl_core_reader r={0};
    kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    size_t checked=0;
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *line=&r.layout.lines[i];
        const char *p=strstr(r.text+line->start,"娘");
        if(!p || p>=r.text+line->end)continue;
        assert(p+strlen("娘〔三〕，")<=r.text+line->end);
        checked++;
    }
    assert(checked==70 && strstr(r.text,"\n〔三〕注釋"));
    size_t at=strstr(r.text,"娘")-r.text,count,a,b;
    kl_core_selection s={at,at+3,0,r.document_hash,1};
    kl_core_selection_box body,small,mixed,start,end;
    assert(!kl_core_selection_geometry(&r,&s,&body,1,&count,&start,&end)&&count==1);
    s.start=at+3;s.end=at+12;
    assert(!kl_core_selection_geometry(&r,&s,&small,1,&count,&start,&end)&&count==1);
    assert(small.w<body.w && small.x>body.x && small.y==body.y+body.h);
    // Outside the painted superscript, the whole column remains tappable.
    assert(!kl_core_selection_hit(&r,body.x,small.y+1,&a,&b)&&a==at+3&&b==at+6);
    uint8_t *shade=malloc((size_t)w*h);
    assert(shade);memset(shade,255,(size_t)w*h);
    assert(!kl_core_reader_shade_range(&r,s.start,s.end,shade,w,68));
    for(int x=0;x<w;x++)
        assert((shade[(size_t)small.y*w+x]!=255)==(x>=small.x && x<small.x+small.w));
    free(shade);
    s.start=at;
    assert(!kl_core_selection_geometry(&r,&s,&mixed,1,&count,&start,&end)&&count==1);
    assert(mixed.x==body.x && mixed.x+mixed.w>=small.x+small.w && mixed.h==body.h+small.h);
    kl_core_reader_close(&r);
    kl_epub_close(&e);
}

static void vertical_label_bases(const kl_core_reader_style *style,const char *font,int w,int h) {
    char html[32768]="<body style='writing-mode:vertical-rl'>";
    for(int i=0;i<70;i++){
        for(int image=0;image<2;image++){
            strcat(html,"<p>");
            for(int j=0;j<i;j++)strcat(html,"木");
            strcat(html,image?"<img src='a' style='height:1em'/><img src='a' style='height:1em'/>"
                               "<sup style='font-size:.625em'>〔四〕</sup>春</p>":
                               "娘？」<sup style='font-size:.625em'> \n\t〔二〕</sup>春</p>");
        }
    }
    strcat(html,"</body>");
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.resource_count==140);
    uint8_t pixels[32*32]={0};
    for(size_t i=0;i<e.document.resource_count;i++){
        const kl_core_document_resource *res=&e.document.resources[i];
        e.images[i]=(kl_core_layout_image){.start=res->start,.end=res->end,.width=32,.height=32,
            .pixel_width=32,.pixel_height=32,.pixels=pixels,.sizing={.height=-1000}};
    }
    e.image_count=140;
    kl_core_reader r={0};kl_book_notes notes={0};
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    int labels=0,pairs=0;
    for(size_t k=0;k<r.layout.page_count;k++){
        const kl_core_text_page *page=&r.layout.pages[k];
        for(size_t i=0;i<page->line_count;i++){
            const kl_core_text_line *line=&r.layout.lines[page->first_line+i];
            const char *p=strstr(r.text+line->start,"娘？」 〔二〕");
            if(p && p<r.text+line->end){
                assert(p+strlen("娘？」 〔二〕")<=r.text+line->end);
                labels++;
            }
            if(!(line->image&1))continue;
            assert(i+2<page->line_count && line[1].image==line->image+1);
            assert(line->y==line[1].y && line->y==line[2].y);
            assert(line[2].end-line[2].start>=9 && !memcmp(r.text+line[2].start,"〔四〕",9));
            pairs++;
        }
    }
    assert(labels==70 && pairs==70);
    kl_core_reader_close(&r);kl_epub_close(&e);
}

static void vertical_legacy_indent(const kl_core_reader_style *style,const char *font,int w,int h) {
    const char html[]="<body style='writing-mode:vertical-rl'>"
        "<p>　　春風</p><p>\ue5e5\ue5e5春風</p><p>\ue5e5\ue5e5「秋」</p>"
        "<p>\ue5e5甲</p><p>乙\ue5e5\ue5e5丙</p><p>\ue5e5\ue5e5\ue5e5丁</p>"
        "<p style='writing-mode:horizontal-tb'>\ue5e5\ue5e5夏</p></body>";
    char json[]="{\"result\":{\"images\":[]}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    kl_book_notes notes={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    for(int indent=0;indent<=1;indent++){
        kl_core_reader r={0};
        kl_core_reader_style options=*style;
        options.indent=indent;
        assert(!kl_epub_open(&e,&notes,&r,&options,w,h,font));
        assert(r.layout.line_count==7);
        const kl_core_text_line *line=r.layout.lines;
        assert(line[0].x==line[1].x&&line[1].x==line[2].x);
        assert(!strncmp(r.text+line[0].start,"春風",6));
        assert(!strncmp(r.text+line[1].start-6,"\ue5e5\ue5e5春風",12));
        assert(!strncmp(r.text+line[2].start,"「秋」",9));
        assert(!strncmp(r.text+line[3].start,"\ue5e5甲",6));
        assert(!strncmp(r.text+line[4].start,"乙\ue5e5\ue5e5丙",12));
        assert(!strncmp(r.text+line[5].start,"\ue5e5\ue5e5\ue5e5丁",12));
        assert(!strncmp(r.text+line[6].start,"\ue5e5\ue5e5夏",9));
        kl_core_reader_close(&r);
    }
    kl_epub_close(&e);
}

static void vertical_verse(const kl_core_reader_style *style,const char *font,int w,int h) {
    char json[]="{\"result\":{\"images\":[],\"publisherCss\":\".verse{padding:2em 0 0}"
        ".signature{text-align:right}.reset{padding-top:0}.hang{text-indent:1em}"
        ".byline{margin:10em 0 0;padding:0;text-indent:0}.byline.clear{margin-inline-start:0}"
        ".deep{margin-top:32em!important;padding-top:1em;text-indent:0}\"}}";
    char html[4096]="<body style='writing-mode:vertical-rl'><p>甲</p><p class='verse'>";
    for(int i=0;i<150;i++)strcat(html,"詩");
    strcat(html,"</p><p class='signature'>乙</p><p class='verse reset'>丙</p>"
        "<p class='verse hang' style='padding-top:1em'>丁</p>"
        "<p class='byline'>戊</p><p class='byline clear'>己</p>"
        "<p class='deep' style='margin:0'>庚</p></body>");
    kl_worker worker={.reply=json,.length=strlen(json)};
    kl_epub e={0};
    kl_core_reader r={0};
    kl_book_notes notes={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.vertical_rl && e.document.block_count==8);
    assert(e.document.blocks[1].style.left_margin==-2000);
    assert(e.document.blocks[2].style.align==KL_CORE_ALIGN_RIGHT);
    assert(!e.document.blocks[3].style.left_margin);
    assert(e.document.blocks[4].style.left_margin==-1000 && e.document.blocks[4].style.indent_units==1001);
    assert(e.document.blocks[5].style.column_margin==-10000);
    assert(e.document.blocks[6].style.column_margin==0);
    assert(e.document.blocks[7].style.column_margin==-32000 && e.document.blocks[7].style.left_margin==-1000);
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    int em=kl_core_reader_text_pixels(&r),columns=0,ends=0,checked=0;
    int limit=(r.height-r.top-r.bottom)/2;
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *ln=&r.layout.lines[i];
        const char *s=r.text+ln->start;
        if(!strncmp(s,"詩",3)){assert(ln->x==2*em);columns++;}
        if(!strncmp(s,"乙",3)){assert(ln->x>h/2);ends++;}
        if(!strncmp(s,"丙",3))assert(!ln->x);
        if(!strncmp(s,"戊",3)){assert(ln->x==(10*em<limit?10*em:limit));checked++;}
        if(!strncmp(s,"己",3)){assert(!ln->x);checked++;}
        if(!strncmp(s,"庚",3)){assert(ln->x==(33*em<limit?33*em:limit));checked++;}
    }
    assert(columns>1 && ends==1 && checked==3);
    kl_core_reader_close(&r);
    kl_epub_close(&e);
    assert(!kl_epub_load(&e,&worker,"<p class='verse'>詩</p>",strlen("<p class='verse'>詩</p>"),NULL));
    assert(!e.document.vertical_rl && !e.document.blocks[0].style.left_margin);
    kl_epub_close(&e);
}

static void supplement_glyphs(const char *path) {
    const char *extra=getenv("KL_TEST_HAN_FONT");
    int supplied=extra&&*extra;
    kl_core_font *primary=kl_core_font_open_plain(path,40);
    kl_core_font *stack=kl_core_font_open(path,40);
    kl_core_font *reference=kl_core_font_open_plain(supplied?extra:"device/data/LegadoRareHan.ttf",40);
    assert(primary&&stack&&reference&&!kl_core_font_fallback_complete());
    assert(strstr(kl_core_font_fallback_identity(),":han:"));
    if(!supplied)assert(!kl_core_font_fallback_directory());
    uint32_t samples[]={0x24aeb,0x20786,0x6625,0x3002};
    for(size_t i=0;i<sizeof(samples)/sizeof(samples[0]);i++){
        uint32_t cp=samples[i];
        int rare=cp>=0x20000;
        kl_core_font *want=rare&&!kl_core_font_has_primary(primary,cp)?reference:primary;
        assert(kl_core_font_has_primary(want,cp));
        assert(kl_core_font_has_glyph(stack,cp));
        unsigned char actual[64*64],expected[64*64];
        memset(actual,255,sizeof(actual));
        memset(expected,255,sizeof(expected));
        assert(kl_core_font_draw(stack,cp,actual,64,64,64,8,48)>0);
        assert(kl_core_font_draw(want,cp,expected,64,64,64,8,48)>0);
        assert(!memcmp(actual,expected,sizeof(actual)));
    }
    kl_core_font_close(reference);
    kl_core_font_close(stack);
    kl_core_font_close(primary);
}

static void sideways_glyphs(kl_core_font *font) {
    enum { W=52,H=41,STRIDE=61 };
    uint8_t normal[W*H],turned[STRIDE*W];
    assert(!kl_core_font_size(font,26));
    // Include clipped edges and stride padding in the comparison.
    const int origins[][2]={{9,32},{-7,31},{41,27},{3,7},{5,51}};
    for(size_t i=0;i<sizeof(origins)/sizeof(*origins);i++){
        int x=origins[i][0],baseline=origins[i][1];
        memset(normal,221,sizeof(normal));
        memset(turned,221,sizeof(turned));
        int step=kl_core_font_draw_gray(font,'R',normal,W,H,W,x,baseline,46);
        assert(step>0);
        size_t cached=kl_core_font_cache_bytes(font);
        assert(kl_core_font_draw_sideways(font,'R',turned,H,W,STRIDE,H-baseline,x,46)==step);
        assert(kl_core_font_cache_bytes(font)==cached);
        unsigned ink=0;
        for(int a=0;a<W;a++){
            for(int b=0;b<H;b++){
                assert(turned[a*STRIDE+H-1-b]==normal[b*W+a]);
                ink+=normal[b*W+a]!=221;
            }
            for(int b=H;b<STRIDE;b++)assert(turned[a*STRIDE+b]==221);
        }
        if(!i)assert(ink);
    }
}

static void vertical_latin(const kl_core_reader_style *style,int w,int h) {
    char text[]="甲Wi.28乙";
    kl_core_reader reader={0};
    assert(!kl_core_reader_prepare(&reader,text,strlen(text),style,w,h));
    reader.vertical_rl=reader.epub_word_spacing=1;
    assert(!kl_core_reader_initial_layout(&reader));
    uint8_t *canvas=malloc((size_t)w*h);
    assert(canvas && !kl_core_reader_render_body(&reader,canvas,w));
    assert(reader.layout.line_count==1);
    const kl_core_text_line *line=reader.layout.lines;
    int x=w-reader.margin-line->y-line->height/2;
    int em=(int)kl_core_font_current_size(reader.body),step=em+em/12;
    int top=reader.top+line->x+step,y=top;
    size_t a,b;
    for(size_t i=3;i<8;i++){
        int advance=kl_core_font_advance(reader.body,text[i]);
        assert(advance>0 && kl_core_reader_glyph_advance(&reader,reader.body,i,text[i])==advance);
        assert(!kl_core_selection_hit(&reader,x,y+advance/2,&a,&b) && a==i && b==i+1);
        y+=advance;
    }
    assert(!kl_core_selection_hit(&reader,x,y+step/2,&a,&b) && a==8 && b==11);
    kl_core_selection selection={3,8,0,reader.document_hash,1};
    kl_core_selection_box box,start,end;
    size_t count;
    assert(!kl_core_selection_geometry(&reader,&selection,&box,1,&count,&start,&end));
    assert(count==1 && box.y==top && box.h==y-top);
    assert(line->text_right==reader.margin+y-reader.top+step);
    free(canvas);
    kl_core_reader_close(&reader);
}

static void vertical_punctuation(const kl_core_reader_style *style,int w,int h) {
    const char *path=getenv("KL_TEST_HORIZONTAL_FACE");
    if(!path||!*path)return;
    const char *text="「」『』《》〈〉（）【】〔〕…—\n，、。！？：；";
    kl_core_reader r={0};
    assert(!kl_core_reader_prepare(&r,text,strlen(text),style,w,h));
    r.vertical_rl=r.epub_word_spacing=1;
    assert(!kl_core_reader_initial_layout(&r));
    size_t bytes=(size_t)w*h;
    uint8_t *expected=malloc(bytes),*actual=malloc(bytes);
    assert(expected&&actual&&r.layout.page_count==1);
    assert(kl_core_font_has_primary(r.body,0xfe41));
    assert(!kl_core_reader_render_body(&r,expected,w));
    kl_core_font_close(r.body);
    r.body=kl_core_font_open_plain(path,kl_core_reader_text_pixels(&r));
    assert(r.body&&!kl_core_font_has_primary(r.body,0xfe41));
    assert(!kl_core_font_weight(r.body,style->weight));
    // Keep horizontal glyphs and metrics identical. Only the fallback has
    // vertical forms, which must render exactly as the complete primary did.
    assert(!kl_core_font_add_fallback(r.body,style->font));
    assert(!kl_core_reader_render_body(&r,actual,w));
    assert(!memcmp(actual,expected,bytes));
    kl_core_reader_close(&r);

    // With no vertical forms anywhere, compare against a clockwise rotation
    // of the original masks, including the odd-pixel space in each cell.
    text="「」『』《》\n〈〉（）【】\n〔〕…—";
    assert(!kl_core_reader_prepare(&r,text,strlen(text),style,w,h));
    r.vertical_rl=r.epub_word_spacing=1;
    kl_core_font_close(r.body);
    r.body=kl_core_font_open_plain(path,kl_core_reader_text_pixels(&r));
    assert(r.body&&!kl_core_font_weight(r.body,style->weight));
    assert(!kl_core_reader_initial_layout(&r)&&r.layout.line_count==3);
    assert(!kl_core_reader_render_body(&r,actual,w));
    memset(expected,255,bytes);
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *line=&r.layout.lines[i];
        int x=w-r.margin-line->y-line->height/2,y=r.top+line->x;
        int base=x+kl_core_font_text_height(r.body)/2-kl_core_font_ascender(r.body);
        for(size_t p=line->start;p<line->end;){
            size_t start=p,a,b;
            uint32_t cp;
            assert(!kl_core_utf8_next(text,line->end,&p,&cp)&&kl_core_font_has_primary(r.body,cp));
            int advance=kl_core_reader_glyph_advance(&r,r.body,start,cp);
            int width=kl_core_font_advance(r.body,cp);
            assert(kl_core_font_draw_sideways(r.body,cp,expected,w,h,w,base,y+(advance-width)/2,0)>0);
            assert(!kl_core_selection_hit(&r,x,y+advance/2,&a,&b)&&a==start&&b==p);
            y+=advance;
        }
    }
    assert(!memcmp(actual,expected,bytes));
    free(expected);free(actual);kl_core_reader_close(&r);
}

static void vertical_dashes(const kl_core_reader_style *style,int w,int h) {
    const char *text="甲——乙\n—";
    kl_core_reader r={0};
    assert(!kl_core_reader_prepare(&r,text,strlen(text),style,w,h));
    r.vertical_rl=r.epub_word_spacing=1;
    assert(!kl_core_reader_initial_layout(&r)&&r.layout.line_count==2);
    uint8_t *canvas=malloc((size_t)w*h);
    assert(canvas&&!kl_core_reader_render_body(&r,canvas,w));
    const kl_core_text_line *line=r.layout.lines;
    int x=w-r.margin-line->y-line->height/2;
    int step=kl_core_reader_glyph_advance(&r,r.body,3,0x2014);
    int top=r.top+line->x+step;
    // The joint is solid even with small type, but both ends have clearance.
    assert(canvas[top*w+x]==255&&canvas[(top+2*step-1)*w+x]==255);
    for(int y=top+step/4;y<top+2*step-step/4;y++)assert(canvas[y*w+x]==0);
    for(int i=0;i<2;i++){
        size_t a,b;
        assert(!kl_core_selection_hit(&r,x,top+i*step+step/2,&a,&b));
        assert(a==3+i*3&&b==a+3);
        kl_core_selection sel={a,b,0,r.document_hash,1};
        kl_core_selection_box box,start,end;
        size_t count;
        assert(!kl_core_selection_geometry(&r,&sel,&box,1,&count,&start,&end));
        assert(count==1&&box.y==top+i*step&&box.h==step);
    }
    free(canvas);
    kl_core_reader_close(&r);
}

static void vertical_unbroken_runs(const kl_core_reader_style *style,int w,int h) {
    char text[32768]="";
    const char *labels[]={"[脂硯。]","(下係)","[𠮷之]","(一七六○)","(第四十八回)"};
    const size_t variants=sizeof(labels)/sizeof(*labels);
    size_t starts[210],ends[210],runs=0;
    for(int i=0;i<70;i++){
        const char *samples[]={labels[i%variants],"——","……"};
        for(size_t k=0;k<3;k++){
            for(int j=0;j<i;j++)strcat(text,"木");
            starts[runs]=strlen(text);
            strcat(text,samples[k]);
            ends[runs++]=strlen(text);
            strcat(text,"春\n");
        }
    }
    kl_core_reader r={0};
    assert(!kl_core_reader_prepare(&r,text,strlen(text),style,w,h));
    r.vertical_rl=r.epub_word_spacing=1;
    assert(!kl_core_reader_initial_layout(&r));
    size_t count=0;
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *line=&r.layout.lines[i];
        while(count<runs && starts[count]<line->end){
            assert(starts[count]>=line->start && ends[count]<=line->end);
            count++;
        }
    }
    assert(count==runs);
    kl_core_reader_close(&r);
}

static void mixed_directions(const kl_core_reader_style *style,const char *font,int w,int h) {
    char json[]="{\"result\":{\"images\":[],\"publisherCss\":\".v{writing-mode:vertical-rl}.h{-epub-writing-mode:horizontal-tb}\"}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    const char *samples[]={
        "<body><div class='v'><p>甲乙<span class='h'>丙</span></p><div class='h'><p>丁戊</p><p>己庚</p></div><p>辛壬</p></div></body>",
        "<body class='h'><p>甲乙丙</p><div class='v'><p>丁戊</p><p>己庚</p></div><p>辛壬</p></body>"
    };
    for(int i=0;i<2;i++){
        kl_epub e={0};kl_book_notes notes={0};kl_core_reader r={0};
        assert(!kl_epub_load(&e,&worker,samples[i],strlen(samples[i]),NULL));
        assert(e.document.vertical_rl==!i&&e.document.flow_count==2);
        assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
        assert(r.layout.page_count==3);
        uint8_t *canvas=malloc((size_t)w*h);
        const char *starts[]={"甲","丁","辛"};
        for(int n=0;n<5;n++){
            size_t k=n<3?n:4-n;
            size_t byte=strstr(r.text,starts[k])-r.text;
            r.page=kl_core_layout_page_at(&r.layout,byte);
            assert(r.page==k&&r.layout.pages[k].start==byte);
            assert(kl_core_reader_vertical(&r)==((k%2)==i));
            assert(canvas&&!kl_core_reader_render_body(&r,canvas,w));
            const kl_core_text_line *line=&r.layout.lines[r.layout.pages[k].first_line];
            int x=r.margin+line->x+2,y=r.top+line->y+line->height/2;
            int dx=1,dy=1;
            kl_core_reader_screen_box(&r,&x,&y,&dx,&dy);
            size_t a,b;
            assert(!kl_core_selection_hit(&r,x,y,&a,&b)&&a==byte&&b==byte+3);
        }
        free(canvas);kl_core_reader_close(&r);kl_epub_close(&e);
    }
}

static int heading_cell(void *ctx,uint32_t cp) {
    (void)ctx;(void)cp;
    return 10;
}

static void vertical_titles(void) {
    const char *text="第十一回　湖畔春風送遠舟　山間秋月照歸人";
    size_t len=strlen(text),cut=strstr(text,"山間")-text;
    kl_core_layout_heading title={.end=len,.measure=heading_cell,.line_height=12,.text_height=10};
    kl_core_layout_config config={.height=250,.line_height=12,.vertical_rl=1,
        .epub_word_spacing=1,.headings=&title,.heading_count=1};
    /* Exact fit, one stranded character, narrow columns, oversize type,
       ordinary prose and horizontal headings. */
    for(int n=0;n<6;n++){
        int cells[]={20,19,14,6,19,19};
        config.width=10*cells[n];
        config.vertical_rl=n!=5;
        title.paragraph=n==4;
        kl_core_layout out={0};
        assert(!kl_core_layout_build(text,len,&config,heading_cell,NULL,&out));
        assert(out.line_count&&out.lines[0].start==0);
        if(!n)assert(out.line_count==1);
        else if(n<=2)assert(out.line_count==2&&out.lines[0].end==cut&&out.lines[1].start==cut);
        else if(n>=4)assert(out.lines[0].end>cut);
        size_t pos=0;
        for(size_t i=0;i<out.line_count;i++){
            const kl_core_text_line *line=&out.lines[i];
            assert(line->start==pos&&line->end>pos&&line->end-pos<=3*cells[n]);
            pos=line->end;
        }
        assert(pos==len);
        kl_core_layout_free(&out);
    }
}

static void vertical_title_hit(const kl_core_reader_style *style,const char *font,int w,int h) {
    char json[]="{\"result\":{\"images\":[],\"publisherCss\":\"body{writing-mode:vertical-rl}\"}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    const char *html="<body><h2>第十一回　湖畔春風送遠舟　山間秋月照歸人</h2><p>正文開始</p></body>";
    kl_epub e={0};kl_book_notes notes={0};kl_core_reader r={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    uint8_t *canvas=malloc((size_t)w*h);
    assert(canvas&&r.vertical_rl&&!kl_core_reader_render_body(&r,canvas,w));
    size_t clause=strstr(r.text,"山間")-r.text,month=clause+9;
    int found=0;
    for(size_t i=0;i<r.layout.line_count;i++){
        const kl_core_text_line *line=&r.layout.lines[i];
        if(month<line->start||month>=line->end)continue;
        assert(line->heading&&line->start<=clause&&line->end>=clause+21);
        kl_core_font *face=kl_core_reader_line_font(&r,line);
        int x=w-r.margin-line->y-line->height/2,y=r.top+line->x;
        unsigned step=0;
        for(size_t pos=line->start;pos<=month;){
            size_t byte=pos;
            uint32_t cp;
            assert(!kl_core_utf8_next(r.text,line->end,&pos,&cp));
            int dy=kl_core_reader_glyph_advance(&r,face,byte,cp);
            y+=byte==month?dy/2:dy+kl_core_line_pad(&r.layout,line,step++);
        }
        size_t a,b;
        assert(!kl_core_selection_hit(&r,x,y,&a,&b)&&a==month&&b==month+3);
        found++;
    }
    assert(found==1);
    free(canvas);kl_core_reader_close(&r);kl_epub_close(&e);
}

static void vertical_colors(const kl_core_reader_style *style,const char *font,int w,int h) {
    char json[]="{\"result\":{\"images\":[],\"publisherCss\":\"body{writing-mode:vertical-rl}.gloss{color:ReD}\"}}";
    kl_worker worker={.reply=json,.length=strlen(json)};
    const char *html="<body><p><span class='gloss'>國</span>"
        "<span style='color:#8c0000'>國</span><span style='color:#2a2a2a'>國</span>"
        "<span style='color:rgb(0, 0, 255)'>國</span><span style='color:rgb(100% 100% 0%)'>國</span>"
        "<span style='color:maroon;color:rgb(0,0,)'>國</span>國</p></body>";
    const uint32_t rgb[]={0xffff0000u,0xff8c0000u,0xff2a2a2au,0xff0000ffu,0xffffff00u,0xff800000u};
    const unsigned gray[]={76,42,42,29,226,38},ink[]={76,68,42,68,102,68,0};
    kl_epub e={0};kl_book_notes notes={0};kl_core_reader r={0};
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL));
    assert(e.document.glyph_style_count==6);
    for(size_t i=0;i<6;i++){
        const kl_core_glyph_style_span *s=&e.document.glyph_styles[i];
        assert((s->flags&KL_CORE_GLYPH_COLOR)&&s->rgb==rgb[i]&&s->gray==gray[i]);
    }
    assert(!kl_epub_open(&e,&notes,&r,style,w,h,font));
    uint8_t *canvas=malloc((size_t)w*h);
    assert(canvas&&r.vertical_rl&&r.layout.line_count==1&&!kl_core_reader_render_body(&r,canvas,w));
    const kl_core_text_line *line=r.layout.lines;
    int x=w-r.margin-line->y-line->height,y=r.top+line->x;
    for(size_t i=0;i<7;i++){
        int dy=kl_core_reader_glyph_advance(&r,r.body,line->start+3*i,0x570b);
        unsigned minimum=255;
        assert(x>=0&&y>=0&&x+line->height<=w&&y+dy<=h);
        for(int v=y;v<y+dy;v++)for(int u=x;u<x+line->height;u++)
            if(canvas[v*w+u]<minimum)minimum=canvas[v*w+u];
        assert(minimum>=ink[i]&&minimum<=ink[i]+10);
        y+=dy;
    }
    free(canvas);kl_core_reader_close(&r);kl_epub_close(&e);
}

static void vertical_epub(const char *font, int w, int h, unsigned ppi) {
    char json[] = "{\"result\":{\"images\":[],\"publisherCss\":\".book{-webkit-writing-mode:vertical-rl}"
                  ".seal{width:1em}.comment{font-size:.75em;color:#8c0000}\"}}";
    kl_worker worker = {.reply=json, .length=strlen(json)};
    const char *html = "<html><body class='book'><p>春風入戶<span class='comment'>側批</span>"
                       "<img class='seal' src='seal.gif' alt='校本'/>花開。</p><p>第二列</p></body></html>";
    kl_epub e = {0};
    assert(!kl_epub_load(&e, &worker, html, strlen(html), NULL));
    kl_core_document *doc = &e.document;
    assert(doc->vertical_rl && doc->resource_count == 1 && doc->resources[0].sizing.width == -1000);
    int comment = 0;
    for (size_t i=0; i<doc->glyph_style_count; ++i) {
        const kl_core_glyph_style_span *s = &doc->glyph_styles[i];
        if (s->scale == 750 && s->rgb == 0xff8c0000u) comment++;
    }
    assert(comment == 1);
    uint8_t seal[42*42]={0};
    e.images[0]=(kl_core_layout_image){.start=doc->resources[0].start,.end=doc->resources[0].end,
        .width=42,.height=42,.pixel_width=42,.pixel_height=42,.pixels=seal,.sizing=doc->resources[0].sizing};
    e.image_count=1;
    kl_core_reader_style style;
    kl_core_reader_style_default(&style, font, 40);
    style.ppi = ppi;
    style.indent = 0;
    vertical_image_axes(&style,font,w,h);
    vertical_seals(&style,font,w,h);
    vertical_comments(&style,font,w,h);
    vertical_title_seals(&style,font,w,h);
    vertical_quoted_glyphs(&style,font,w,h,"「","」，");
    vertical_quoted_glyphs(&style,font,w,h,"(",")[濫]");
    vertical_quoted_glyphs(&style,font,w,h,"(坎坎)[","]");
    vertical_quoted_glyphs(&style,font,w,h,"《石","記》，");
    vertical_superscripts(&style,font,w,h);
    vertical_label_bases(&style,font,w,h);
    vertical_legacy_indent(&style,font,w,h);
    vertical_verse(&style,font,w,h);
    vertical_latin(&style,w,h);
    vertical_punctuation(&style,w,h);
    vertical_dashes(&style,w,h);
    kl_core_reader_style dash_style=style;
    dash_style.px=KL_CORE_READER_SIZE_MIN;
    vertical_dashes(&dash_style,w,h);
    dash_style.px=KL_CORE_READER_SIZE_MAX;
    dash_style.weight=6;
    vertical_dashes(&dash_style,w,h);
    vertical_unbroken_runs(&style,w,h);
    mixed_directions(&style,font,w,h);
    vertical_colors(&style,font,w,h);
    vertical_title_hit(&style,font,w,h);
    kl_core_reader reader = {0};
    kl_book_notes notes = {0};
    assert(!kl_epub_open(&e, &notes, &reader, &style, w, h, font));
    uint8_t *page = malloc((size_t)w*h);
    assert(page && reader.vertical_rl && !kl_core_reader_render_body(&reader, page, w));
    const kl_core_text_line *first = reader.layout.lines;
    int x = w-reader.margin-first->y-first->height/2;
    int y = reader.top+first->x;
    int step = kl_core_reader_glyph_advance(&reader,reader.body,0,0x6625);
    size_t a,b;
    assert(!kl_core_selection_hit(&reader,x,y+step/2,&a,&b) && a==0 && b==3);
    assert(!kl_core_selection_hit(&reader,x,y+step+step/2,&a,&b) && a==3 && b==6);
    kl_core_selection selection = {0,6,0,reader.document_hash,1};
    kl_core_selection_box box,start,end;
    size_t count;
    assert(!kl_core_selection_geometry(&reader,&selection,&box,1,&count,&start,&end));
    assert(count==1 && x>=box.x && x<box.x+box.w && box.y==y && box.h==2*step);
    assert(!kl_core_selection_draw(&reader,&selection,page,w));
    assert(!kl_core_reader_shade_range(&reader,0,6,page,w,68));
    free(page);
    kl_core_reader_close(&reader);
    kl_epub_close(&e);
    e=(kl_epub){0};
    html="<body class='book'><p><span class='comment'>"
         "<img src='a.gif' style='width:50%;height:32px'/>"
         "<img src='b.gif' style='width:1em;height:2em'/></span></p></body>";
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL) && e.document.resource_count==2);
    const kl_core_image_sizing *fixed=&e.document.resources[0].sizing;
    assert(fixed->width==-50000 && fixed->percent==1 && fixed->height==32);
    const kl_core_image_sizing *scaled=&e.document.resources[1].sizing;
    assert(scaled->width==-750 && scaled->height==-1500);
    kl_epub_close(&e);
    e=(kl_epub){0};
    html="<html class='book'><body style='writing-mode: horizontal-tb'><p>橫排</p></body></html>";
    assert(!kl_epub_load(&e,&worker,html,strlen(html),NULL) && !e.document.vertical_rl);
    kl_epub_close(&e);

    // A publisher's final full-width blank paragraphs can overflow the last
    // column. Keep their source positions without an empty page turn.
    char tail[2048]="卷末";
    for(int i=0;i<100;i++) strcat(tail,"\n　");
    style.skip_blank_lines=0;
    for(int visible=0;visible<2;visible++){
        if(visible) strcat(tail,"末");
        reader=(kl_core_reader){0};
        size_t bytes=strlen(tail);
        assert(!kl_core_reader_prepare(&reader,tail,bytes,&style,w,h));
        reader.vertical_rl=reader.epub_word_spacing=1;
        assert(!kl_core_reader_initial_layout(&reader));
        assert(visible ? reader.layout.page_count>1 : reader.layout.page_count==1);
        assert(reader.layout.pages[reader.layout.page_count-1].next==bytes);
        assert(reader.length==bytes);
        if(!visible) {
            // A whitespace source range can stand for a visible note or seal.
            kl_core_layout_marker note={.start=bytes-3,.end=bytes,.label="注"};
            assert(!kl_core_reader_set_markers(&reader,&note,1) && reader.layout.page_count>1);
            assert(!kl_core_reader_set_markers(&reader,NULL,0) && reader.layout.page_count==1);
            kl_core_layout_image art={.start=bytes-3,.end=bytes,.width=42,.height=42,
                .pixel_width=42,.pixel_height=42,.pixels=seal};
            assert(!kl_core_reader_set_images(&reader,&art,1) && reader.layout.page_count>1);
            assert(!kl_core_reader_set_images(&reader,NULL,0) && reader.layout.page_count==1);
        }
        kl_core_reader_close(&reader);
    }
}

static void illustrated_selection(const char *font, int w, int h, unsigned ppi) {
    const char *text = "开篇。\n风起了。\n〔插图〕\n船入港。\n结尾。";
    const char *prose = "开篇。\n风起了。\n船入港。\n结尾。";
    size_t first = strstr(text, "\n〔插图〕") - text, last = strstr(text, "船入港") - text;
    char json[256];
    snprintf(json, sizeof(json),
             "{\"result\":{\"imageEdits\":[{\"first\":%zu,\"last\":%zu,\"join\":\"\\n\"}]}}",
             first, last);
    kl_worker worker = {.reply = json, .length = strlen(json)};
    kl_text_projection *projection = NULL;
    kl_text_projection_illustrations(&projection, &worker, text, strlen(text));
    assert(projection);
    kl_core_reader_style style;
    kl_core_reader_style_default(&style, font, 36);
    style.ppi = ppi;
    uint8_t pixels[100 * 15] = {0};
    kl_core_layout_image im = {.start = first + 1, .end = last - 1, .width = 100, .height = 15,
                               .pixel_width = 100, .pixel_height = 15, .pixels = pixels};
    for (int decoded = 0; decoded <= 1; ++decoded) {
        kl_core_reader reader = {0};
        assert(!kl_core_reader_prepare(&reader, text, strlen(text), &style, w, h));
        if (decoded) assert(!kl_core_reader_set_images(&reader, &im, 1));
        assert(!kl_core_reader_initial_layout(&reader));
        kl_text_projection_bind(&reader, projection);
        kl_text_view raw = kl_reader_original(&reader);
        assert(!strcmp(raw.text, prose));
        size_t start = strstr(text, "风起") - text, end = strstr(text, "\n结尾") - text;
        kl_core_selection sel = {start, end, 0, reader.document_hash, 1};
        char quote[KL_CORE_SELECTION_QUOTE_BYTES];
        assert(!kl_core_selection_text(&reader, &sel, quote) && !strcmp(quote, "风起了。\n船入港。"));
        size_t count, offset;
        kl_core_selection_box a, b;
        assert(!kl_core_selection_geometry(&reader, &sel, NULL, 0, &count, &a, &b) && count == 2);
        kl_annotation mark = {.document = raw.hash, .start = start, .end = start + strlen(quote),
                              .chapter = "one", .quote = "风起了。\n船入港。"};
        assert(!kl_annotation_resolve(&mark, &reader, &offset) && offset == start);
        assert(kl_text_to_original(&reader, end, KL_TEXT_END) == mark.end);
        /* The synced note was taken on a device without the paragraph break
           or the picture. Compare the entire stroke, including its right end. */
        kl_annotation older = {.chapter="one", .quote="风起了。　 船入港。", .note="靠岸",
                               .contextual=1, .unique_quote=1, .before="开篇。", .after="结尾。"};
        older.end = strlen(older.quote);
        kl_annotations marks = {.entries=&older, .count=1};
        kl_annotations_capture_anchors(&marks, &reader, "one");
        assert(!kl_annotation_resolve(&older, &reader, &offset) && offset == start);
        assert(older.resolved_start == mark.start && older.resolved_end == mark.end);
        size_t size = (size_t)w*h;
        uint8_t *old_ink = calloc(1, size), *ink = calloc(1, size);
        assert(old_ink && ink);
        assert(!kl_annotations_draw_ink(&marks, &reader, "one", old_ink, w));
        marks.entries = &mark;
        assert(!kl_annotations_draw_ink(&marks, &reader, "one", ink, w));
        assert(memchr(ink, 90, size) && !memcmp(old_ink, ink, size));
        free(old_ink);
        free(ink);
        older.end = older.start;
        marks.entries = &older;
        assert(kl_annotations_bookmarked(&marks, &reader, "one"));
        assert(kl_reader_restore_original_anchor(&reader, first) == first + 1);
        kl_text_projection_bind(&reader, NULL);
        if (decoded) assert(kl_core_selection_text(&reader, &sel, quote));
        else assert(!kl_core_selection_text(&reader, &sel, quote) && strstr(quote, "〔插图〕"));
        kl_core_reader_close(&reader);
    }
    kl_text_projection_free(projection);
}

static void cross_page_ink(const char *font, const char *position, int w, int h) {
    char text[18001], path[1024];
    for (size_t i=0; i<sizeof(text)-1; i+=3) memcpy(text+i,"海",3);
    text[sizeof(text)-1]=0;
    kl_core_reader r={0};
    assert(!kl_core_reader_open(&r,text,strlen(text),font,w,h,36));
    assert(r.layout.page_count>=2);
    const kl_core_text_line *line=&r.layout.lines[r.layout.pages[1].first_line];
    size_t cut=line->start;
    assert(cut>=3 && cut%3==0);
    assert(snprintf(path,sizeof(path),"%s.cross",position)<(int)sizeof(path));
    kl_annotations marks={0};
    kl_annotations_load(&marks,path);
    assert(marks.writable && !marks.count);
    marks.view=KL_MARKS_SELECT;
    marks.selection=(kl_core_selection){cut-3,cut,0,r.document_hash,1};
    assert(kl_annotations_turn(&marks,&r,1,2));
    assert(r.page==1 && marks.selection.start==cut-3 && marks.selection.end==cut+3);
    kl_core_selection_box first,last;
    size_t count;
    assert(!kl_core_selection_geometry(&r,&marks.selection,NULL,0,&count,&first,&last));
    int y=r.top+line->y+line->height, unit=w<h?w:h;
    if (y<first.y+first.h) y=first.y+first.h;
    if (y<last.y+last.h) y=last.y+last.h;
    assert(kl_annotations_tap(&marks,&r,"one",kl_core_ui_unit(unit,92),
                              y+kl_core_ui_unit(unit,55),0)==KL_MARKS_CLOSE);
    kl_annotations_free(&marks);
    kl_annotations_load(&marks,path);
    assert(marks.count==1 && !strcmp(marks.entries[0].quote,"海海"));
    assert(marks.entries[0].start==cut-3 && marks.entries[0].end==cut+3);
    size_t size=(size_t)w*h;
    uint8_t *canvas=malloc(size);
    assert(canvas);
    for (int page=1; page>=0; --page) {
        assert(r.page==(size_t)page);
        memset(canvas,255,size);
        assert(!kl_annotations_draw_ink(&marks,&r,"one",canvas,w));
        size_t i=0;
        while (i<size && canvas[i]==255) ++i;
        assert(i<size);
        if (page==1) {
            marks.selection=(kl_core_selection){cut,cut+3,1,r.document_hash,1};
            assert(kl_annotations_turn(&marks,&r,-1,1));
            assert(marks.selection.start==cut-3 && marks.selection.end==cut+3);
        }
    }
    free(canvas);
    unlink(marks.path);
    kl_annotations_free(&marks);
    kl_core_reader_close(&r);
}

static void menu_preserves_ink(const char *font, int width, int height) {
    const char *text = "第一行。\n第二行。\n海风穿过港口。\n归航。";
    kl_core_reader reader = {0};
    assert(!kl_core_reader_open(&reader, text, strlen(text), font, width, height, 36));
    kl_annotation mark = {.chapter = "one", .document = reader.document_hash, .quote = "海风穿过港口"};
    mark.start = (size_t)(strstr(text, mark.quote) - text);
    mark.end = mark.start + strlen(mark.quote);
    kl_annotations marks = {.entries = &mark, .count = 1};
    size_t size = (size_t)width * height;
    uint8_t *canvas = malloc(size), *page = malloc(size);
    assert(canvas && page);
    int top = kl_reader_menu_header_bottom(&reader), bottom = kl_reader_menu_top(&reader);
    assert(top >= 0 && bottom > top && bottom <= height);
    size_t start = (size_t)top * width, bytes = (size_t)(bottom - top) * width;
    assert(!kl_core_reader_render_body(&reader, canvas, width));
    memcpy(page, canvas, size);
    assert(!kl_annotations_draw_ink(&marks, &reader, "one", canvas, width));
    assert(memcmp(page + start, canvas + start, bytes));
    memcpy(page, canvas, size);
    kl_reader_chrome chrome = {.chapter = "one", .chapter_number = 1, .chapter_count = 1,
                               .directory = 1, .menu = 1};
    assert(!kl_reader_draw_chrome(&reader, canvas, width, chrome));
    assert(memcmp(page, canvas, size));
    assert(!memcmp(page + start, canvas + start, bytes));
    chrome.menu = 0;
    chrome.match_index = 1;
    chrome.match_count = KL_FIND_MAX_HITS;
    assert(!kl_reader_draw_chrome(&reader, canvas, width, chrome));
    int unit = width < height ? width : height;
    int xs[] = {10,35,62,90};
    for (int i = 0; i < 4; ++i)
        assert(kl_reader_match_hit(width,height,width*xs[i]/100,height-kl_core_ui_unit(unit,35)) == KL_MATCH_PREVIOUS+i);
    assert(kl_reader_match_hit(width,height,width/2,0) == KL_MATCH_NONE);
    marks.view = KL_MARKS_SELECT;
    marks.selection = (kl_core_selection){0,3,0,reader.document_hash,1};
    kl_core_selection_box a, b;
    size_t count;
    assert(!kl_core_selection_geometry(&reader, &marks.selection, NULL, 0, &count, &a, &b));
    int y = reader.top + reader.layout.lines[0].y + reader.layout.lines[0].height;
    if (y < a.y+a.h) y = a.y+a.h;
    if (y < b.y+b.h) y = b.y+b.h;
    y += kl_core_ui_unit(unit,55);
    assert(kl_annotations_tap(&marks,&reader,"one",kl_core_ui_unit(unit,636),y,0) == KL_MARKS_DRAW);
    assert(!strcmp(kl_core_clipboard_text(),"第"));
    assert(kl_annotations_tap(&marks,&reader,"one",kl_core_ui_unit(unit,500),y,0) == KL_MARKS_FIND);
    assert(!strcmp(marks.input.text,"第"));
    kl_core_clipboard_clear();
    free(page);
    free(canvas);
    kl_core_reader_close(&reader);
}

static void notebook(kl_core_font *font, int w, int h, const char *inbox) {
    kl_core_reader r = {.width = w, .height = h, .chrome = font};
    kl_core_eink screen = {.line_length = w, .page_count = 1, .render_buffer = malloc((size_t)w*h)};
    assert(screen.render_buffer);
    kl_chapter chapters[] = {{.url = "a", .name = "序章"}, {.url = "b", .name = "歸途", .opening_url = "intro"}};
    kl_book book = {.chapters = chapters, .count = 2};
    kl_annotations marks = {.writable = 1, .count = 80};
    marks.entries = calloc(marks.count, sizeof(*marks.entries));
    assert(marks.entries);
    for (size_t i = 0; i < marks.count; ++i) {
        kl_annotation *entry = &marks.entries[i];
        entry->chapter = i == 79 ? "intro" : i == 6 ? "b" : "a";
        strcpy(entry->quote, "灯塔");
        if (i % 3) entry->end = strlen(entry->quote);
        if (i % 3 == 1) strcpy(entry->note, "记录");
    }
    strcpy(marks.entries[79].note, "Harbour 807");
    for (int i = 0; i < 290; ++i) strcat(marks.entries[79].quote, "夜航\n");
    marks.entries[79].end = strlen(marks.entries[79].quote);
    int s = w < h ? w : h;
    int row_y = kl_core_ui_unit(s, 352), tab_y = kl_core_ui_unit(s, 144);
    int input_y = kl_core_ui_unit(s, 240);
    unsigned original = kl_core_font_current_size(font);
    kl_annotations_list(&marks);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    strcpy(book.reading_name, "海岸/夜");
    if (inbox) {
        assert(!kl_annotations_export(&marks, &book, inbox, 1));
        assert(!kl_annotations_export(&marks, &book, inbox, 1));
    }
    assert(marks.totals[0] == 80 && marks.totals[1] == 27 && marks.totals[2] == 26 && marks.totals[3] == 27);
    assert(kl_annotations_tap(&marks, &r, "a", w*7/8, tab_y, 0) == KL_MARKS_DRAW);
    assert(marks.filter == KL_MARK_NOTE);
    assert(kl_annotations_tap(&marks, &r, "a", -1, -1, 1) == KL_MARKS_DRAW);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    assert(kl_annotations_tap(&marks, &r, "a", w/2, row_y, 0) == KL_MARKS_DRAW);
    assert(marks.item < 79 && marks.entries[marks.item].note[0]);
    assert(kl_annotations_back(&marks) == KL_MARKS_DRAW && marks.list_page == 1);
    assert(kl_annotations_tap(&marks, &r, "a", w/2, input_y, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_SEARCH && !kl_annotations_draw(&marks, &r, &screen, &book));
    kl_core_text_keyboard_layout kb;
    assert(!kl_core_text_keyboard_geometry(&marks.input, w, h, &kb));
    assert(kl_core_text_input_set(&marks.input, "  HARBOUR  ") >= 0);
    assert(kl_annotations_tap(&marks, &r, "a", kb.submit.x+1, kb.submit.y+1, 0) == KL_MARKS_DRAW);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    assert(!marks.list_page && marks.totals[0] == 1 && marks.totals[3] == 1);
    int export_x = w-kl_core_ui_unit(s, 123), export_y = kl_core_ui_unit(s, 36);
    assert(kl_annotations_tap(&marks, &r, "a", export_x, export_y, 0) == KL_MARKS_DRAW);
    assert(marks.choosing_format && !kl_annotations_draw(&marks, &r, &screen, &book));
    assert(kl_annotations_tap(&marks, &r, "a", w-kl_core_ui_unit(s, 333), export_y, 0) == KL_MARKS_EXPORT_MD);
    assert(!marks.choosing_format && marks.filter == KL_MARK_NOTE);
    if (inbox) assert(!kl_annotations_export(&marks, &book, inbox, 0));
    assert(kl_annotations_tap(&marks, &r, "a", w/2, row_y, 0) == KL_MARKS_DRAW);
    assert(marks.item == 79 && marks.view == KL_MARKS_ITEM);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    assert(marks.detail_pages > 1);
    while (marks.detail_page + 1 < marks.detail_pages) {
        assert(kl_annotations_tap(&marks, &r, "a", -1, -1, 1) == KL_MARKS_DRAW);
        assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    }
    assert(kl_annotations_tap(&marks, &r, "a", -1, -1, 1) == KL_MARKS_IDLE);
    assert(kl_annotations_tap(&marks, &r, "a", w/6, h-kl_core_ui_unit(s, 55), 0) == KL_MARKS_OPEN);
    assert(kl_annotations_tap(&marks, &r, "a", w*5/6, h-kl_core_ui_unit(s, 55), 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_DELETE);
    assert(kl_annotations_tap(&marks, &r, "a", w*5/6, h-kl_core_ui_unit(s, 55), 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_ITEM && marks.count == 80);
    assert(kl_annotations_back(&marks) == KL_MARKS_DRAW && marks.filter == KL_MARK_NOTE);
    assert(kl_annotations_tap(&marks, &r, "a", w/2, input_y, 0) == KL_MARKS_DRAW);
    assert(kl_core_text_input_set(&marks.input, "归途") >= 0);
    kl_set_simplified(1);
    assert(kl_annotations_tap(&marks, &r, "a", kb.submit.x+1, kb.submit.y+1, 0) == KL_MARKS_DRAW);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    assert(marks.totals[0] == 2 && marks.totals[1] == 1 && marks.totals[3] == 1);
    kl_set_simplified(0);
    assert(kl_annotations_tap(&marks, &r, "a", w-kl_core_ui_unit(s, 100), input_y, 0) == KL_MARKS_DRAW);
    assert(!kl_annotations_draw(&marks, &r, &screen, &book));
    assert(!marks.query[0] && marks.totals[0] == 80);
    assert(kl_core_font_current_size(font) == original);
    free(marks.entries);
    free(screen.render_buffer);
}

/* Exercise the actual editor and reload the saved data after both delete choices. */
static void save_notebook(const char *position) {
    kl_core_reader reader = {.width = 1072, .height = 1448};
    kl_annotations marks = {0};
    kl_annotations_load(&marks, position);
    assert(marks.writable);
    marks.count = marks.capacity = 1;
    marks.entries = calloc(1, sizeof(*marks.entries));
    assert(marks.entries);
    kl_annotation *entry = marks.entries;
    entry->chapter = strdup("test");
    strcpy(entry->quote, "原文");
    strcpy(entry->note, "想法");
    entry->start = 4;
    entry->end = 10;
    marks.view = KL_MARKS_ITEM;
    marks.from_list = 1;
    assert(kl_annotations_tap(&marks, &reader, "test", 850, 1395, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_DELETE);
    marks.writable = 0;
    assert(kl_annotations_tap(&marks, &reader, "test", 200, 1395, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_ITEM && marks.notice && !strcmp(entry->note, "想法"));
    marks.writable = 1;
    assert(kl_annotations_tap(&marks, &reader, "test", 850, 1395, 0) == KL_MARKS_DRAW);
    assert(kl_annotations_tap(&marks, &reader, "test", 200, 1395, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_LIST && marks.results_dirty);
    kl_annotations_free(&marks);
    kl_annotations_load(&marks, position);
    assert(marks.count == 1 && !marks.entries[0].note[0] && !strcmp(marks.entries[0].quote, "原文"));
    assert(marks.entries[0].start == 4 && marks.entries[0].end == 10);
    marks.view = KL_MARKS_ITEM;
    marks.from_list = 1;
    assert(kl_annotations_tap(&marks, &reader, "test", 536, 1395, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_EDIT && kl_core_text_input_set(&marks.input, "新笔记") >= 0);
    kl_core_text_keyboard_layout kb;
    assert(!kl_core_text_keyboard_geometry(&marks.input, 1072, 1448, &kb));
    assert(kl_annotations_tap(&marks, &reader, "test", kb.submit.x+1, kb.submit.y+1, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_ITEM && !strcmp(marks.entries[0].note, "新笔记"));
    assert(kl_annotations_tap(&marks, &reader, "test", 850, 1395, 0) == KL_MARKS_DRAW);
    assert(kl_annotations_tap(&marks, &reader, "test", 536, 1395, 0) == KL_MARKS_DRAW);
    kl_annotations_free(&marks);
    kl_annotations_load(&marks, position);
    assert(marks.writable && !marks.count);
    kl_annotations_free(&marks);
}

static const char damaged[] =
    "{\"version\":1,\"items\":["
    "{\"chapter\":\"a\",\"document\":\"0000000000000001\",\"start\":0,\"end\":0,\"quote\":\"海浪\",\"note\":\"\"},"
    "{\"chapter\":\"a\",\"document\":\"0000000000000001\",\"start\":1,\"end\":2,\"quote\":\"错误\",\"note\":\"\"},"
    "{\"chapter\":\"a\",\"document\":\"0000000000000002\",\"start\":2,\"end\":8,\"quote\":\"灯塔\",\"note\":\"完好的笔记\"}],"
    "\"androidImports\":[\"h:42\"],\"webdavObserved\":{\"account\":\"old\",\"ids\":[\"lost\"]}}";

/* Force a short backup write without changing filesystem permissions, even as root. */
static void backup_failure(kl_annotations *marks, kl_core_reader *reader, int x, int y) {
    struct rlimit original;
    assert(!getrlimit(RLIMIT_FSIZE, &original));
    struct rlimit full = original;
    full.rlim_cur = 16;
    void (*handler)(int) = signal(SIGXFSZ, SIG_IGN);
    assert(handler != SIG_ERR && !setrlimit(RLIMIT_FSIZE, &full));
    kl_marks_action result = kl_annotations_tap(marks, reader, "a", x, y, 0);
    assert(!setrlimit(RLIMIT_FSIZE, &original) && signal(SIGXFSZ, handler) != SIG_ERR);
    assert(result == KL_MARKS_DRAW && marks->view == KL_MARKS_LIST && marks->export_notice);
    assert(!marks->writable && !marks->saved_revision && marks->damaged_original);
    size_t size = 0;
    char *current = kl_read_text(marks->path, sizeof(damaged), &size);
    assert(current && !strcmp(current, damaged));
    free(current);
}

static int recovery_button_x(int w, int h) {
    return w - kl_core_ui_unit(w < h ? w : h, 294);
}

static void recover_notebook(kl_core_font *font, int w, int h, const char *position, int commit) {
    kl_core_reader reader = {.width=w, .height=h, .chrome=font};
    kl_core_eink screen = {.line_length=w, .page_count=1, .render_buffer=malloc((size_t)w*h)};
    kl_chapter chapter = {.url="a", .name="序章"};
    kl_book book = {.chapters=&chapter, .count=1};
    strcpy(book.reading_name, "预览");
    char path[1024];
    snprintf(path, sizeof(path), "%s.annotations.json", position);
    assert(screen.render_buffer && !kl_storage_replace_text(path, damaged));
    kl_annotations marks = {0};
    kl_annotations_load(&marks, position);
    assert(marks.damaged_original && !marks.writable && marks.count == 2 && marks.invalid_entries == 1);
    assert(!marks.webdav_observed && marks.android_imports && !strcmp(marks.entries[1].note, "完好的笔记"));
    assert(kl_annotations_toggle_bookmark(&marks, &reader, "a") < 0 && !marks.saved_revision);
    kl_annotations_list(&marks);
    assert(!kl_annotations_draw(&marks, &reader, &screen, &book));
    if (commit) assert(!kl_annotations_export(&marks, &book, position, 1));
    int unit = w < h ? w : h;
    int y = kl_core_ui_unit(unit, 38), rx = recovery_button_x(w, h);
    assert(kl_annotations_tap(&marks, &reader, "a", w/2, kl_core_ui_unit(unit, 352), 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_ITEM && !kl_annotations_draw(&marks, &reader, &screen, &book));
    assert(kl_annotations_tap(&marks, &reader, "a", w*4/5, h-y, 0) == KL_MARKS_IDLE);
    assert(kl_annotations_back(&marks) == KL_MARKS_DRAW);
    assert(kl_annotations_tap(&marks, &reader, "a", rx, y, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_RECOVER && !kl_annotations_draw(&marks, &reader, &screen, &book));
    assert(kl_annotations_tap(&marks, &reader, "a", w/5, h-y, 0) == KL_MARKS_DRAW);
    assert(!marks.writable && marks.view == KL_MARKS_LIST && !marks.saved_revision);
    assert(kl_annotations_tap(&marks, &reader, "a", rx, y, 0) == KL_MARKS_DRAW);
    if (commit) {
        backup_failure(&marks, &reader, w*4/5, h-y);
        assert(kl_annotations_tap(&marks, &reader, "a", rx, y, 0) == KL_MARKS_DRAW);
    } else assert(!kl_storage_replace_text(path, "newer"));
    assert(kl_annotations_tap(&marks, &reader, "a", w*4/5, h-y, 0) == KL_MARKS_DRAW);
    assert(marks.view == KL_MARKS_LIST && marks.writable == commit && marks.saved_revision == (unsigned)commit);
    kl_annotations_free(&marks);
    if (commit) {
        kl_annotations_load(&marks, position);
        assert(marks.writable && marks.count == 2 && !marks.webdav_observed && marks.android_imports);
        kl_annotations_free(&marks);
    } else {
        size_t size = 0;
        char *current = kl_read_text(path, 128, &size);
        assert(current && !strcmp(current, "newer"));
        free(current);
    }
    free(screen.render_buffer);
}

static void truncated_notebook(const char *position) {
    char path[1024], raw[sizeof(damaged)];
    snprintf(path, sizeof(path), "%s.annotations.json", position);
    strcpy(raw, damaged);
    *strstr(raw, "完好") = 0;
    assert(!kl_storage_replace_text(path, raw));
    kl_annotations marks = {0};
    kl_annotations_load(&marks, position);
    assert(!marks.writable && marks.incomplete && marks.count == 1 && !strcmp(marks.entries[0].quote, "海浪"));
    kl_annotations_free(&marks);
    const char *bad[] = {"{\"version\":2,\"items\":[]}", "{\"version\":1,\"items\":[{}]}",
        "{\"version\":1,\"items\":[],\"items\":[]}", "{\"version\":1,\"version\":2,\"items\":[]}", "broken"};
    for (size_t i=0; i<sizeof(bad)/sizeof(*bad); ++i) {
        assert(!kl_storage_replace_text(path, bad[i]));
        kl_annotations_load(&marks, position);
        assert(!marks.writable && !marks.damaged_original && !marks.count);
        kl_annotations_free(&marks);
    }
}

// Called by reader_scan_replay.py with URLs from the real catalog.
static void scan_book(int argc, char **argv) {
    kl_book book = {.count = argc-10, .linear_count = argc-10};
    snprintf(book.source, sizeof(book.source), "%s", argv[3]);
    snprintf(book.book_url, sizeof(book.book_url), "%s", argv[4]);
    snprintf(book.toc_url, sizeof(book.toc_url), "%s", argv[5]);
    int section = !strcmp(argv[10], "--section");
    size_t current = 0, first = 0, limit = book.count;
    if (section) {
        assert(argc == 14);
        current = strtoul(argv[11], NULL, 10);
        first = strtoul(argv[12], NULL, 10);
        limit = strtoul(argv[13], NULL, 10);
        book.count = book.linear_count = 0;
        kl_worker job = {0};
        assert(!kl_book_request_toc(&book, 0, 0, &job, argv[1], argv[2]));
        int status = 0;
        for (int i = 0; !status && i < 15000; ++i) {
            usleep(1000);
            status = kl_worker_poll(&job);
        }
        assert(status == 1 && !kl_book_take_toc(&book, &job));
        kl_worker_close(&job);
        assert(first <= current && current < limit && limit <= book.linear_count);
    } else {
        book.chapters = calloc(book.count, sizeof(*book.chapters));
        assert(book.chapters);
        for (size_t i = 0; i < book.count; i++) book.chapters[i].url = argv[i+10];
    }
    size_t expected = strtoul(argv[7], NULL, 10);
    kl_find f = {0};
    kl_core_reader r = {.width = 1072, .height = 1448};
    for (int attempt = 0; attempt < 2; attempt++) {
        kl_find_open(&f, section ? KL_FIND_CHAPTER : KL_FIND_BOOK);
        f.document = current + 1;
        assert(kl_core_text_input_set(&f.input, argv[6]) >= 0);
        kl_core_text_keyboard_layout kb;
        assert(!kl_core_text_keyboard_geometry(&f.input, r.width, r.height, &kb));
        assert(kl_find_event(&f, &book, &r, r.width, r.height, kb.submit.x+1, kb.submit.y+1,
                             0, 0, NULL) == KL_FIND_REDRAW && f.scan.running);
        assert(f.scan.first == first && f.scan.scanned == first && f.scan.limit == limit);
        kl_find_poll(&f, &book, argv[1], argv[2], 0);
        if (!attempt) {
            assert(kl_find_event(&f, &book, &r, r.width, r.height, -1, -1, 0, 1, NULL) == KL_FIND_CANCEL);
            assert(!f.scan.worker.pid && !f.scan.running && !f.scan.hits);
        }
    }
    int resumed = 0;
    for (unsigned i = 1; i <= 15000 && f.scan.running; i++) {
        usleep(1000);
        kl_find_poll(&f, &book, argv[1], argv[2], i);
        if (!resumed && book.count == 520 && f.count && f.scan.scanned < book.count) {
            assert(kl_find_select(&f,0) && !f.scan.worker.pid && !f.scan.running);
            assert(kl_find_resume(&f,&book,&r) && f.scan.running && f.count == 1);
            resumed = 1;
        }
    }
    if (book.count == 520) assert(resumed && f.count == 2 && f.scan.hits[1].chapter == 516);
    assert(!f.notice && !f.scan.running && !f.scan.worker.pid);
    assert(f.scan.scanned == limit && f.scan.skipped == strtoul(argv[9], NULL, 10));
    for (size_t i = 0; i < f.count; i++) assert(f.scan.hits[i].chapter >= first && f.scan.hits[i].chapter < limit);
    assert(f.scan.total == expected && f.count == (expected > KL_FIND_MAX_HITS ? KL_FIND_MAX_HITS : expected));
    if (expected) {
        size_t target;
        assert(kl_find_event(&f, &book, &r, r.width, r.height, 500, 380, 0, 0, &target) == KL_FIND_OPEN);
        assert(f.selected.chapter == strtoul(argv[8], NULL, 10) && f.selected.hash && *f.selected.snippet);
        assert(target == f.selected.start && f.match_end == target + strlen(argv[6]));
        if (section) printf("section=%zu file=%zu byte=%zu matches=%zu\n", current, f.selected.chapter, target, f.count);
    }
    if (expected > KL_FIND_MAX_HITS) {
        assert(kl_find_select(&f, f.rows+1) && kl_find_resume(&f,&book,&r));
        assert(f.page == 1 && !f.scan.running && f.scan.current == f.rows+2);
    }
    if (section && expected) assert(kl_find_resume(&f, &book, &r) && !f.scan.running);
    kl_find_clear_scan(&f);
    if (section) kl_book_close(&book);
    else free(book.chapters);
}

static void check_endnote_position(const char *base) {
    char path[1024];
    assert(snprintf(path,sizeof(path),"%s.endnote",base)<(int)sizeof(path));
    kl_chapter chapter={.url="local://test/0"};
    kl_book book={.source=KL_LOCAL_SOURCE,.toc_url="local://test",.chapters=&chapter,.count=1,.linear_count=1};
    char text[]="正文〔二〕此处仍是正文，下文继续。\n〔二〕此处是章末校注。";
    size_t source=strlen("正文"),target=(size_t)(strstr(text,"〔二〕此处是")-text);
    kl_core_reader reader={.text=text,.length=strlen(text),.anchor=target,.px=42,.document_hash=123};
    kl_position saved;
    assert(!kl_book_save_at(&book,0,&reader,source,path,NULL,NULL));
    assert(reader.anchor==target && !kl_book_read_position(path,book.source,book.toc_url,&saved));
    assert(saved.anchor==source && !strcmp(saved.context,text+source));
    assert(kl_book_save_at(&book,0,&reader,SIZE_MAX,path,NULL,NULL));
    assert(!kl_book_read_position(path,book.source,book.toc_url,&saved) && saved.anchor==source);
    assert(!kl_book_save(&book,0,&reader,path,NULL,NULL));
    assert(!kl_book_read_position(path,book.source,book.toc_url,&saved) && saved.anchor==target);
    assert(!remove(path));
}

static void check_endnotes(void) {
    const char *css="body{writing-mode:vertical-rl}sup{vertical-align:super;font-size:.625em}.n{font-size:.75em}";
    const char *cases[]={
        "<body><p>字<sup>〔一〕</sup>甲<sup>〔二〕</sup></p><p class='n'>　〔一〕〔二〕合注</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><p class='n'>〔一〕甲</p>"
        "<h3>另篇</h3><p>文<sup>〔一〕</sup></p><p class='n'>〔一〕乙</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><p class='n'>〔二〕缺号</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><p class='n'>〔一〕甲</p><p class='n'>〔一〕乙</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><p>〔一〕非注</p></body>",
        "<body><p>字<a href='#x'><sup>〔一〕</sup></a></p><p id='x' class='n'>〔一〕原链接</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><h3>另篇</h3><p class='n'>〔一〕乙</p></body>",
        "<body><p>字<sup>〔一〕</sup></p><p class='n'>〔一〕</p></body>"
    };
    for(size_t i=0;i<sizeof(cases)/sizeof(*cases);i++){
        kl_core_document d={0};
        assert(!kl_epub_parse_document(&d,cases[i],strlen(cases[i]),"",0,css,strlen(css)));
        kl_epub_endnote *refs=NULL;
        assert(kl_epub_endnotes(&d,&refs)==(i<2?2:0));
        if(!i){
            assert(refs[0].target==refs[1].target);
            assert(!strncmp(d.text+refs[0].target,"〔一〕〔二〕合注",strlen("〔一〕〔二〕合注")));
            assert(refs[0].target_end-refs[0].target==strlen("〔一〕〔二〕"));
        }
        if(i==1) assert(refs[0].target<refs[1].start && refs[1].start<refs[1].target);
        free(refs);
        d.vertical_rl=0;
        assert(!kl_epub_endnotes(&d,&refs) && !refs);
        kl_core_document_free(&d);
    }
}

int main(int argc, char **argv) {
    check_endnotes();
    if (argc > 10) { scan_book(argc, argv); return 0; }
    assert(argc == 3);
    if (!strcmp(argv[1], "--repair-notes")) {
        kl_annotations marks = {0};
        kl_core_reader reader = {.width=1072, .height=1448};
        kl_annotations_load(&marks, argv[2]);
        assert(marks.damaged_original && !marks.writable);
        kl_annotations_list(&marks);
        int rx = recovery_button_x(reader.width, reader.height);
        int y = kl_core_ui_unit(reader.width, 38);
        assert(kl_annotations_tap(&marks, &reader, NULL, rx, y, 0) == KL_MARKS_DRAW);
        assert(marks.view == KL_MARKS_RECOVER);
        assert(kl_annotations_tap(&marks, &reader, NULL, reader.width*4/5, reader.height-y, 0) == KL_MARKS_DRAW);
        assert(marks.writable && marks.saved_revision == 1);
        kl_annotations_free(&marks);
        return 0;
    }
    check_endnote_position(argv[2]);
    save_notebook(argv[2]);
    vertical_titles();
    truncated_notebook(argv[2]);
    kl_core_font *font = kl_core_font_open_plain(argv[1], 24);
    assert(font);
    menu_text_contrast(font);
    sideways_glyphs(font);
    supplement_glyphs(argv[1]);
    vertical_style_budget();
    /* An editor in a dialog can use the full viewport below the status bar.
       Shelf search must leave the navigation bar visible and tappable too. */
    for (int landscape = 0; landscape <= 1; ++landscape) {
        int w = landscape ? 800 : 600;
        int h = (landscape ? 600 : 800) - kl_core_ui_unit(w, 64);
        test_keyboard(font, w, h);
        test_keyboard(font, w, h - kl_core_ui_library_nav_height(w));
    }
    int profiles[][2] = {{600,800}, {758,1024}, {1072,1448}, {1080,1440}, {1236,1648}, {1264,1680},
                         {1272,1696}, {1404,1872}, {1860,2480}, {1986,2648}};
    for (size_t i = 0; i < sizeof(profiles)/sizeof(profiles[0]); ++i) {
        unsigned ppi = i == 0 ? 167 : i == 1 ? 212 : 300;
        vertical_epub(argv[1], profiles[i][0], profiles[i][1], ppi);
        vertical_epub(argv[1], profiles[i][1], profiles[i][0], ppi);
        test_themes(argv[1], argv[2], profiles[i][0], profiles[i][1], ppi);
        test_themes(argv[1], argv[2], profiles[i][1], profiles[i][0], ppi);
        illustrated_selection(argv[1], profiles[i][0], profiles[i][1], ppi);
        illustrated_selection(argv[1], profiles[i][1], profiles[i][0], ppi);
        test_keyboard(font, profiles[i][0], profiles[i][1]);
        test_keyboard(font, profiles[i][1], profiles[i][0]);
        exercise(font, profiles[i][0], profiles[i][1]);
        exercise(font, profiles[i][1], profiles[i][0]);
        cross_page_ink(argv[1], argv[2], profiles[i][0], profiles[i][1]);
        cross_page_ink(argv[1], argv[2], profiles[i][1], profiles[i][0]);
        menu_preserves_ink(argv[1], profiles[i][0], profiles[i][1]);
        menu_preserves_ink(argv[1], profiles[i][1], profiles[i][0]);
        notebook(font, profiles[i][0], profiles[i][1], i ? NULL : argv[2]);
        notebook(font, profiles[i][1], profiles[i][0], NULL);
        recover_notebook(font, profiles[i][0], profiles[i][1], argv[2], i == 0);
        recover_notebook(font, profiles[i][1], profiles[i][0], argv[2], 0);
        printf("%d x %d portrait and landscape OK\n", profiles[i][0], profiles[i][1]);
    }
    kl_core_font_close(font);
}
