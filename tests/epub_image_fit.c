#include "reader/layout.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int advance(void *context, uint32_t cp) {
    (void)context;
    (void)cp;
    return 24;
}

static void check(kl_core_layout_config config, kl_core_layout_image image,
                  const char *text, int together) {
    kl_core_layout layout = {0};
    image.start = (size_t)(strchr(text, '#') - text);
    image.end = image.start + 1;
    assert(!kl_core_layout_build_images(text, strlen(text), &config, advance, NULL,
                                        &image, 1, &layout));
    if (together) {
        assert(layout.page_count == 1 && layout.line_count == 3);
        const kl_core_text_line *art = &layout.lines[1], *caption = &layout.lines[2];
        assert(art->image == 1 && art->start == image.start && art->end == image.end);
        assert(art->height < image.height && art->height * 5 >= image.height * 4);
        assert(abs(art->width * image.height - art->height * image.width) <= image.height / 2);
        assert(art->y >= layout.lines[0].y + config.text_height);
        assert(caption->y >= art->y + art->height + config.paragraph_gap);
        assert(caption->y + config.text_height <= config.height);
        assert(caption->start == strlen(text) - 1);
        assert(kl_core_layout_page_at(&layout, caption->start) == 0);
    } else {
        assert(layout.page_count > 1 && kl_core_layout_page_at(&layout, image.start) == 1);
    }
    kl_core_layout_free(&layout);
}

static void check_inline_axes(int vertical, unsigned flags) {
    const char text[] = "甲#乙\n丙#丁\n戊#己";
    const size_t paragraph = sizeof("甲#乙\n") - 1;
    const size_t cuts[] = {paragraph, 2 * paragraph};
    kl_core_layout_config config = {
        .width = 420, .height = 600, .font_size = 40, .line_height = 56,
        .text_height = 48, .epub_word_spacing = 1, .vertical_rl = vertical,
        .flow_breaks = cuts, .flow_count = 2
    };
    kl_core_layout_image images[3];
    for (unsigned i = 0; i < 3; i++) {
        size_t start = paragraph * i + strlen("甲");
        images[i] = (kl_core_layout_image){.start = start, .end = start + 1,
            .width = 42, .height = 42, .sizing = {.height = -750}, .flags = flags};
    }
    kl_core_layout layout = {0};
    assert(!kl_core_layout_build_images(text, strlen(text), &config, advance, NULL,
                                        images, 3, &layout));
    assert(layout.page_count == 3);
    for (unsigned i = 0; i < 3; i++) {
        assert(layout.pages[i].line_count == 3);
        const kl_core_text_line *art = &layout.lines[layout.pages[i].first_line + 1];
        assert(art->image == i + 1 && art->height == 30);
        int space = config.text_height - art->height;
        int horizontal_offset = flags & KL_CORE_IMAGE_BASELINE ? space : 0;
        assert(art->image_y == ((vertical ^ (i & 1)) ? space / 2 : horizontal_offset));
    }
    kl_core_layout_free(&layout);
}

static void check_editorial_column(void) {
    /* A correction that fits a fresh column moves together. If the column
       itself is too short, use the seam between the two complete readings. */
    const char *pair="前文(原)[改]春";
    for(int cells=4;cells<=9;cells++){
        kl_core_layout_config config={.width=cells*24,.height=48,.font_size=24,
            .line_height=48,.text_height=48,.epub_word_spacing=1,.vertical_rl=1};
        kl_core_layout layout={0};
        assert(!kl_core_layout_build_images(pair,strlen(pair),&config,advance,NULL,NULL,0,&layout));
        if(cells<8){
            assert(layout.lines[0].end==strlen("前文"));
            assert(layout.lines[1].start==strlen("前文"));
            assert(layout.lines[1].end==(cells<6?strlen("前文(原)"):
                   cells==6?strlen("前文(原)[改]"):strlen(pair)));
        }else assert(layout.lines[0].end>=strlen("前文(原)[改]"));
        kl_core_layout_free(&layout);
    }
    const char *spaced="前文(制) [治]法";
    kl_core_layout_config short_column={.width=7*24,.height=48,.font_size=24,
        .line_height=48,.text_height=48,.epub_word_spacing=1,.vertical_rl=1};
    kl_core_layout spaced_layout={0};
    assert(!kl_core_layout_build_images(spaced,strlen(spaced),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.lines[0].end==strlen("前文"));
    assert(spaced_layout.lines[1].end==strlen("前文(制) [治]"));
    kl_core_layout_free(&spaced_layout);
    const char *title="前文《紅樓夢》，春";
    assert(!kl_core_layout_build_images(title,strlen(title),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.lines[0].end==strlen("前文"));
    assert(spaced_layout.lines[1].end==strlen(title));
    kl_core_layout_free(&spaced_layout);
    const char *quoted="甲乙丙「《問菊》第一";
    assert(!kl_core_layout_build_images(quoted,strlen(quoted),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.lines[0].end==strlen("甲乙丙"));
    assert(spaced_layout.lines[1].end==strlen(quoted));
    kl_core_layout_free(&spaced_layout);
    const char *terms[]={"甲乙丙「𤫫瓟斝」","甲乙丙『甲乙丙丁』"};
    for(size_t i=0;i<2;i++){
        const char *term=terms[i];
        assert(!kl_core_layout_build_images(term,strlen(term),&short_column,advance,NULL,NULL,0,&spaced_layout));
        assert(spaced_layout.line_count==2 && spaced_layout.lines[0].end==strlen("甲乙丙"));
        assert(spaced_layout.lines[1].end==strlen(term));
        kl_core_layout_free(&spaced_layout);
    }
    const char *dialogue="甲乙丙「甲乙丙丁戊」";
    assert(!kl_core_layout_build_images(dialogue,strlen(dialogue),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.lines[0].end==strlen("甲乙丙「甲乙丙"));
    kl_core_layout_free(&spaced_layout);
    kl_core_layout_config tiny=short_column;
    tiny.width=4*24;
    const char *small="「𤫫瓟斝」";
    assert(!kl_core_layout_build_images(small,strlen(small),&tiny,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.line_count==2 && spaced_layout.lines[0].end==strlen("「𤫫瓟"));
    assert(spaced_layout.lines[1].start==spaced_layout.lines[0].end && spaced_layout.lines[1].end==strlen(small));
    kl_core_layout_free(&spaced_layout);
    /* A long name should fill the current column normally. */
    const char *long_title="甲乙《甲乙丙丁戊己庚辛壬癸》";
    assert(!kl_core_layout_build_images(long_title,strlen(long_title),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.lines[0].end==strlen("甲乙《甲乙丙丁"));
    kl_core_layout_free(&spaced_layout);
    const char *narrow="〈甲乙丙丁戊己庚辛〉。";
    assert(!kl_core_layout_build_images(narrow,strlen(narrow),&short_column,advance,NULL,NULL,0,&spaced_layout));
    assert(spaced_layout.line_count==2 && spaced_layout.lines[0].end==strlen("〈甲乙丙丁戊己"));
    kl_core_layout_free(&spaced_layout);
    const char *text="(第二十九回)、春";
    for(int cells=5;cells<=8;cells++){
        kl_core_layout_config config={.width=cells*24,.height=48,.font_size=24,
            .line_height=48,.text_height=48,.epub_word_spacing=1,.vertical_rl=1};
        kl_core_layout layout={0};
        assert(!kl_core_layout_build_images(text,strlen(text),&config,advance,NULL,NULL,0,&layout));
        assert(layout.page_count==2 && layout.line_count==2);
        /* If the whole label plus stop can't fit, keep 回)、 together. */
        size_t expected=cells==8?strlen("(第二十九回)、"):strlen("(第二十九");
        assert(layout.lines[0].end==expected && layout.lines[1].start==expected);
        kl_core_layout_free(&layout);
    }
}

int main(void) {
    check_editorial_column();
    for (int vertical = 0; vertical <= 1; vertical++) {
        check_inline_axes(vertical, 0);
        check_inline_axes(vertical, KL_CORE_IMAGE_BASELINE);
    }
    static const int screens[][2] = {
        {600, 800}, {758, 1024}, {1072, 1448}, {1272, 1696}, {1986, 2648}
    };
    for (size_t i = 0; i < sizeof screens / sizeof *screens; i++) {
        int w = screens[i][0], h = screens[i][1];
        kl_core_layout_config config = {
            .width = w, .height = h, .epub_word_spacing = 1, .font_size = h / 24,
            .line_height = h * 6 / 100, .text_height = h / 20, .paragraph_gap = h / 100
        };
        kl_core_layout_image image = {.width = w, .height = h};
        const char *short_text = "a\n#\nb";
        check(config, image, short_text, 1);
        check(config, image, "a\r\n#\r\nb", 1);
        check(config, image, "a\nb\nc\nd\n#\ne", 0);
        image.flags = KL_CORE_IMAGE_FULL_PAGE;
        check(config, image, short_text, 0);
        image.flags = KL_CORE_IMAGE_FIT_WIDTH;
        check(config, image, short_text, 0);
        image.flags = 0;
        image.sizing.width = w;
        check(config, image, short_text, 0);
        image.sizing.width = 0;
        config.epub_word_spacing = 0;
        check(config, image, short_text, 0);
    }
    puts("PASS EPUB image and caption placement, source offsets and sizing constraints");
    return 0;
}
