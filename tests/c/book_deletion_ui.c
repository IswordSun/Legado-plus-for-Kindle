// SPDX-License-Identifier: AGPL-3.0-only
// Include the native shelf to exercise hit targets and the actual dialog.
// Arguments: FONT INBOX OUTPUT_DIRECTORY WIDTH HEIGHT
#include "library.c"
#undef NDEBUG
#include <assert.h>

static void capture(library *ui, painter *p, geometry g, const char *dir, const char *name) {
    memset(p->c, 255, (size_t)p->w * p->h);
    assert(!draw_shelf_details(ui, p, g));
    char path[512];
    int length = snprintf(path, sizeof(path), "%s/%s.pgm", dir, name);
    assert(length > 0 && (size_t)length < sizeof(path));
    FILE *out = fopen(path,"wb");
    assert(out && fprintf(out, "P5\n%d %d\n255\n", p->w, p->h) > 0);
    assert(fwrite(p->c, 1, (size_t)p->w * p->h, out) == (size_t)p->w * p->h);
    assert(!fclose(out));
}
static void press(library *ui, geometry g, kl_core_ui_box b) {
    assert(b.w > 0 && b.h > 0);
    tap_detail_management(ui, g, (kl_core_ui_box){0}, b.x + b.w / 2, b.y + b.h / 2);
}
int main(int argc, char **argv) {
    assert(argc == 6);
    static library ui;
    static kl_shelf_cache cache;
    static item book = {.name="潮汐来信", .url="https://example.test/one", .source="test.legado.json"};
    ui.shelf_cache = &cache;
    ui.inbox = argv[2];
    ui.detail_book = &book;
    ui.detail_manage = 1;
    int w = atoi(argv[4]), h = atoi(argv[5]);
    kl_core_font *font = kl_core_font_open(argv[1], 32);
    assert(font);
    painter p = {calloc(w, h), w, h, w, font};
    assert(p.c);
    geometry g = layout(&(kl_core_eink){.xres = w, .yres = h});
    detail_management menu = arrange_detail_management(g, &ui);
    capture(&ui, &p, g, argv[3], "management");
    press(&ui, g, menu.rows[DETAIL_REMOVE]);
    assert(ui.managed_book && ui.confirm_remove == ARCHIVE_BOOK);
    press(&ui, g, arrange_book_actions(g,&ui).cancel);
    assert(!ui.managed_book && !ui.confirm_remove);
    for (int type = 0; type < 3; type++) {
        if (type) book.source = KL_LOCAL_SOURCE;
        if (type == 2) book.remote_file = book.cloud_only = 1;
        menu = arrange_detail_management(g, &ui);
        press(&ui, g, menu.rows[DETAIL_DELETE]);
        assert(ui.managed_book && ui.confirm_remove == DELETE_BOOK && ui.confirm_cache);
        book_action_panel dialog = arrange_book_actions(g, &ui);
        assert(dialog.box.y >= 0 && dialog.box.y + dialog.box.h <= h);
        assert(dialog.cancel.x + dialog.cancel.w < dialog.clear.x);
        if (!type) capture(&ui, &p, g, argv[3], "confirm");
        press(&ui, g, dialog.cancel);
        assert(!ui.managed_book && !ui.confirm_remove && !ui.confirm_cache && ui.pending == IDLE);
        assert(ui.detail_manage && ui.detail_book == &book);
    }
    free(p.c);
    kl_core_font_close(font);
    puts("PASS removal vs delete dialog, cancel, online, local and cloud books");
    return 0;
}
