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

int main(void) {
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
