// Offline pixel tests. No Kindle display, worker, network or account required.
#include "library.c"
#undef NDEBUG
#include <assert.h>

static int ink(painter *p, kl_core_ui_box b) {
    assert(b.x >= 0 && b.y >= 0 && b.x+b.w <= p->w && b.y+b.h <= p->h);
    int count = 0;
    for (int y = b.y; y < b.y+b.h; ++y)
        for (int x = b.x; x < b.x+b.w; ++x)
            count += p->c[y*p->s+x] < 180;
    return count;
}

static void check_label(painter *p, kl_core_ui_box b, const char *text, int px) {
    assert(!kl_core_font_size(p->font, kl_core_ui_text_size(p->w, px)));
    int width = 0;
    for (size_t at = 0, n = strlen(text); at < n;) {
        uint32_t cp;
        assert(!kl_core_utf8_next(text,n,&at,&cp));
        int step = kl_core_font_advance(p->font, cp);
        assert(step > 0);
        width += step;
    }
    assert(width <= b.w && ink(p,b) > 0);
}

static void check_fast_start(painter *p, geometry g) {
    geometry view = settings_viewport(g);
    app_geometry panel = arrange_app(view);
    unsetenv("KL_FAST_START_FILE");
    assert(!arrange_settings_home(view, &panel).h);
    kl_core_ui_box original = panel.rows[SETTINGS_ROWS];
    char path[] = "/tmp/legado-fast-start.XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0 && !close(fd) && !unlink(path));
    assert(!setenv("KL_FAST_START_FILE", path, 1));
    panel = arrange_app(view);
    kl_core_ui_box toggle = arrange_settings_home(view, &panel);
    kl_core_ui_box prev = panel.rows[SETTINGS_ROWS - 1], last = panel.rows[SETTINGS_ROWS];
    assert(toggle.h >= kl_core_ui_unit(g.width, 38));
    assert(prev.y + prev.h < toggle.y && toggle.y + toggle.h < last.y);
    assert(last.y + last.h <= view.height && last.x == toggle.x && last.w == toggle.w);
    assert(!fast_start_enabled(path));
    memset(p->c, 255, (size_t)p->s * p->h);
    assert(!draw_fast_start(p, toggle));
    int off = ink(p, toggle);
    assert(off && !ink(p, prev) && !ink(p, last));
    toggle_fast_start(path);
    assert(fast_start_enabled(path));
    assert(!draw_fast_start(p, toggle) && ink(p, toggle) > off);
    toggle_fast_start(path);
    assert(!fast_start_enabled(path));
    assert(!symlink("missing", path));
    assert(!fast_start_enabled(path) && !strcmp(toggle_fast_start(path), "保存失败"));
    assert(!unlink(path));
    panel = arrange_app(view);
    arrange_settings_rows(view, &panel, 0);
    assert(panel.rows[SETTINGS_ROWS].y == original.y && panel.rows[SETTINGS_ROWS].h == original.h);
    unsetenv("KL_FAST_START_FILE");
}

static void check_screen(kl_core_font *font, int width, int height, int missing, const char *out) {
    static library ui;
    geometry g = layout(&(kl_core_eink){.xres=width,.yres=height});
    painter p = {malloc((size_t)(width+1)*g.height),width,g.height,width+1,font};
    assert(p.c);
    check_fast_start(&p, g);
    upgrade_panel panel = arrange_upgrade(g);
    kl_core_ui_box button = tool_row(g,5);
    assert(panel.action.x == button.x && panel.action.y == button.y &&
           panel.action.w == button.w && panel.action.h == button.h);
    int px = kl_core_ui_text_size(width,30);
    assert(!kl_core_font_size(font,px));
    upgrade_byline byline = arrange_byline(font,panel.byline,!missing);
    int left = byline.credit.x + byline.credit.w, right = byline.author.x;
    int gap = kl_core_ui_unit(width,12);
    assert(abs(byline.credit.x + byline.author.x + byline.author.w - width) <= 1);
    assert(panel.title.y > g.header && panel.title.y + panel.title.h <= panel.byline.y);
    assert(panel.byline.y + panel.byline.h <= panel.headline.y);
    assert(byline.credit.y == byline.author.y && byline.credit.y == panel.byline.y);
    if (missing) {
        assert(byline.avatar.w == 0 && right-left == gap);
    } else {
        assert(left + gap == byline.avatar.x && byline.avatar.x + byline.avatar.w + gap == right);
        assert(byline.avatar.w*10 >= px*13 && byline.avatar.w*10 <= px*15);
        assert(byline.avatar.y >= panel.byline.y && byline.avatar.y + byline.avatar.h <= panel.byline.y + panel.byline.h);
    }
    assert(panel.headline.y + panel.headline.h <= panel.details[0].y);
    assert(panel.details[2].y + panel.details[2].h <= panel.hint.y);
    assert(panel.hint.y + panel.hint.h <= button.y && button.y+button.h < g.height);
    const char *states[] = {"available","current","ready","network","space","invalid","checking","downloading"};
    for (size_t i = 0; i < sizeof(states)/sizeof(states[0]); ++i) {
        memset(p.c,255,(size_t)p.s*p.h);
        memset(&ui.tools.upgrade,0,sizeof(ui.tools.upgrade));
        ui.pending = i >= 6 ? TOOL_JOB : IDLE;
        ui.tools.upgrade.downloading = i == 7;
        ui.tools.upgrade.progress = i == 7 ? 63 : -1;
        if (i < 6) strcpy(ui.tools.upgrade.status,states[i]);
        if (i <= 2 || i == 7) {
            strcpy(ui.tools.upgrade.current,"0.7.1");
            strcpy(ui.tools.upgrade.version,"0.7.2");
            strcpy(ui.tools.upgrade.route,"github");
            ui.tools.upgrade.bytes = 45321710;
        }
        assert(!upgrade_draw(&p,g,&ui));
        if (!missing) assert(ink(&p,byline.avatar) > byline.avatar.w*byline.avatar.h/6);
        assert(!ink(&p,(kl_core_ui_box){left,panel.byline.y,gap,panel.byline.h}));
        assert(!ink(&p,(kl_core_ui_box){right-gap,panel.byline.y,gap,panel.byline.h}));
        assert(!kl_core_font_size(font,kl_core_ui_text_size(width,46)));
        int title_width = upgrade_text_width(font,"开源阅读plus");
        int margin = (width-title_width)/2;
        assert(!ink(&p,(kl_core_ui_box){0,panel.title.y,margin-2,panel.title.h}));
        assert(!ink(&p,(kl_core_ui_box){width-margin+2,panel.title.y,margin-2,panel.title.h}));
        check_label(&p,panel.title,"开源阅读plus",46);
        check_label(&p,byline.credit,"开发者",30);
        check_label(&p,byline.author,"Isword先生",30);
        assert(ink(&p,panel.headline) && ink(&p,panel.hint) && ink(&p,button));
        if (i == 0 || i == 7) {
            for (int j = 0; j < 3; ++j) assert(ink(&p,panel.details[j]));
        }
        for (int y = 0; y < p.h; ++y) assert(p.c[y*p.s+p.w] == 255);
        if (out && i == 0) {
            char path[1024];
            assert(snprintf(path,sizeof(path),"%s/%dx%d.pgm",out,width,height) < (int)sizeof(path));
            FILE *f = fopen(path,"wb");
            assert(f);
            fprintf(f,"P5\n%d %d\n255\n",p.w,p.h);
            for (int y = 0; y < p.h; ++y)
                assert(fwrite(p.c+y*p.s,1,p.w,f) == (size_t)p.w);
            assert(!fclose(f));
        }
    }
    kl_core_ui_box link = tool_row(g,6);
    assert(link.y > panel.action.y+panel.action.h && link.y+link.h <= g.height);
    check_label(&p,link,"项目仓库与问题反馈  ›",31);
    memset(p.c,255,(size_t)p.s*p.h);
    assert(!project_draw(&p,g));
    int line = kl_core_ui_unit(width,72);
    check_label(&p,(kl_core_ui_box){0,g.header+line/2,width,line},KL_PROJECT_PATH,30);
    assert(ink(&p,(kl_core_ui_box){0,g.header+2*line,width,g.height-g.header-4*line}) > 200);
    free(p.c);
}

int main(int argc, char **argv) {
    assert(argc == 3 || argc == 4 || argc == 6);
    int missing = !strcmp(argv[2],"missing");
    kl_core_font *font = kl_core_font_open(argv[1],24);
    assert(font);
    const int sizes[][2] = {{600,800},{758,1024},{1072,1448},{1080,1440},{1236,1648},
                            {1264,1680},{1272,1696},{1404,1872},{1860,2480},{1986,2648}};
    int count = 0;
    for (size_t i = 0; i < sizeof(sizes)/sizeof(sizes[0]); ++i) {
        if (argc == 6 && (sizes[i][0] != atoi(argv[4]) || sizes[i][1] != atoi(argv[5]))) continue;
        for (int j = 0; j < 2; ++j) {
            check_screen(font,sizes[i][j],sizes[i][1-j],missing,argc >= 4 ? argv[3] : NULL);
            count++;
        }
    }
    assert(count > 0);
    kl_core_font_close(font);
    printf("Upgrade settings, %d layouts x 8 states passed (%s)\n",count,argv[2]);
}
