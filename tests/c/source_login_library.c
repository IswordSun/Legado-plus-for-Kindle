/* Linked with source_login_ui.c so the login dialog is opened by a real
   source_view response and a tap on the correct source, even after sorting. */
#define _DEFAULT_SOURCE
#define _POSIX_C_SOURCE 200809L
#include "worker.h"
#include <string.h>

/* Only the layout fixture uses this sentinel instead of a worker path. */
static const char no_network[] = "layout-only";
static char shelf_request[512];
static int library_start(kl_worker *worker,const char *program,const char *state,
                         const char *request,size_t length) {
    if (program!=no_network) return kl_worker_start(worker,program,state,request,length);
    if (length>=sizeof(shelf_request) || *shelf_request) return -1;
    memcpy(shelf_request,request,length);
    shelf_request[length]=0;
    return 0;
}

#include "settings/wifi_address.h"
static int test_wifi_ip(char *ip,char *mask) {
    strcpy(ip,"127.0.0.1");
    strcpy(mask,"255.0.0.0");
    return 0;
}
#define wifi_ip test_wifi_ip
#define kl_worker_start library_start
#define kl_core_eink_present present_buffer
#include "library.c"
#undef kl_worker_start
#undef NDEBUG
#include <assert.h>
#include <unistd.h>

void save_screen(const char *name);
void render_test_book(const kl_selection *selected,kl_content_mode mode);
int login_from_shelf(kl_login *d);

static void tap_box(library *ui,kl_core_eink *display,kl_core_font *font,kl_core_ui_box box) {
    assert(box.w>0 && box.h>0 && tap(ui,display,font,layout(display),box.x+box.w/2,box.y+box.h/2));
}

/* Drive the actual Wi-Fi upload worker via the same private socket and touch
   handlers as a device. Only the emulated interface is replaced by loopback. */
void wifi_library_ui(kl_core_eink *display,kl_core_font *font,const char *program,
                     const char *state,const char *inbox) {
    static library ui;
    static kl_shelf_cache cache;
    kl_auto_sync sync={.state=state,.inbox=inbox,.program=program,.progress=state};
    ui.state=state; ui.inbox=inbox; ui.program=program; ui.auto_sync=&sync; ui.shelf_cache=&cache;
    static kl_selection selection;
    static kl_downloads queue;
    ui.selection=&selection; ui.downloads=&queue; ui.progress=state;
    kl_shelf_controls_init(&ui.controls);
    ui.dav_field=-1; ui.view=SHELF; ui.columns=4; ui.importing=IMPORT_METHODS;
    geometry g=layout(display);
    tap_box(&ui,display,font,arrange_import(g,0).wifi);
    assert(ui.importing==IMPORT_WIFI && ui.uploader.sidecar);
    int started=0,reviewed=0;
    for(int i=0;i<6000 && ui.uploader.pid;i++) {
        if (poll_upload(&ui) && ui.uploader.pid) {
            if (!started && ui.upload_url[0]) {
                started=1;
                printf("{\"address\":\"%s\",\"code\":\"%s\"}\n",ui.upload_url,ui.upload_code);
                fflush(stdout);
            }
            if (ui.review_sources) {
                assert(ui.review_sources==1 && !strcmp(ui.review_title,"样本"));
                assert(!draw(&ui,font,display,g,1));
                save_screen("wifi-review.pgm");
                import_geometry popup=arrange_import(g,1);
                assert(popup.decline.x+popup.decline.w<popup.accept.x);
                tap_box(&ui,display,font,reviewed ? popup.accept : popup.decline);
                assert(!ui.review_sources);
                reviewed++;
            }
        }
        poll(NULL,0,25);
    }
    assert(started && reviewed==2 && !ui.uploader.pid && ui.importing==IMPORT_HIDDEN);
    assert(sync.returned_to_shelf && ui.upload_counts[0]==1 && ui.upload_counts[1]==1 &&
           ui.upload_counts[2]==1 && ui.upload_counts[3]==3 && ui.upload_counts[4]==1);
    for(int i=0;ui.pending!=IDLE && i<1200;i++) { receipt(&ui); poll(NULL,0,20); }
    assert(ui.notice && !strcmp(ui.notice,"已导入 7 项"));
    assert(ui.rows.count==1 && !draw(&ui,font,display,g,1));
    save_screen("wifi-result.pgm");
    // Uploading a wallpaper must never switch the current mode.
    kl_wallpaper_load(state,&ui.wallpaper);
    assert(ui.wallpaper.mode==KL_WALLPAPER_SYSTEM && !*ui.wallpaper.fixed);
    ui.settings_page=APP_WALLPAPER;
    app_geometry panel=arrange_app(settings_viewport(g));
    tap_box(&ui,display,font,panel.rows[0]);
    tap_box(&ui,display,font,panel.rows[4]);
    assert(ui.settings_page==APP_WALLPAPER_PICK && ui.wallpaper_files.count==1);
    tap_box(&ui,display,font,panel.rows[0]);
    assert(!draw(&ui,font,display,g,1));
    save_screen("wifi-wallpaper.pgm");
    kl_wallpaper_load(state,&ui.wallpaper);
    assert(!strcmp(ui.wallpaper.fixed,"月光 01.PNG"));
    char rotation[KL_WALLPAPER_NAME];
    int width=0,height=0,solid=0,transparent=0;
    uint8_t *pixels=kl_wallpaper_pick_image(state,inbox,&ui.wallpaper,0,&width,&height,rotation);
    assert(pixels && width>0 && height>0);
    for(int i=0;i<width*height;i++) {
        solid |= pixels[2*i+1]==255;
        transparent |= pixels[2*i+1]==0;
    }
    assert(solid && transparent);
    free(pixels);
    kl_wallpaper_list_close(&ui.wallpaper_files);
    free_list(&ui.rows);
    puts("PASS Wi-Fi import, private confirmation, summary and transparent sleep wallpaper");
}

static void resource_wait(library *ui) {
    assert(ui->pending==SYNC_RESOURCES);
    for(int i=0;ui->pending!=IDLE && i<2000;i++) {
        receipt(ui);
        if(ui->pending!=IDLE) poll(NULL,0,15);
    }
    assert(ui->pending==IDLE);
}

void resource_library_ui(kl_core_eink *display,kl_core_font *font,const char *program,
                         const char *state,const char *inbox) {
    static library ui;
    static kl_shelf_cache cache;
    kl_auto_sync sync={.state=state,.inbox=inbox,.program=program,.progress=state};
    ui.state=state;
    ui.inbox=inbox;
    ui.program=program;
    ui.auto_sync=&sync;
    ui.shelf_cache=&cache;
    ui.dav_field=-1;
    ui.settings_page=APP_WEBDAV;
    geometry g=layout(display),content=settings_viewport(g);
    app_geometry panel=arrange_app(content);
    fit_dav_settings(content,&panel,0);
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-cloud.pgm");
    tap_box(&ui,display,font,panel.rows[DAV_CONTENT_ROW]);
    assert(ui.settings_page==APP_DAV_CONTENT);
    panel=arrange_app(content);
    fit_dav_settings(content,&panel,1);
    int first=KL_DAV_SYNC_LIBRARY, browse=KL_DAV_FIELD_COUNT-first;
    assert(panel.rows[browse+2].y+panel.rows[browse+2].h<=g.nav.top);
    assert(!reading_resources_enabled(inbox));
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-defaults.pgm");
    // Both the right thumb and the left text should toggle the same value.
    for(int i=first;i<KL_DAV_FIELD_COUNT;i++) {
        char value[2];
        kl_core_ui_box box=panel.rows[i-first];
        int enabled=i<KL_DAV_SYNC_FONTS;
        assert(!kl_dav_get(inbox,(kl_dav_field)i,value,sizeof(value)) && value[0]=='0'+enabled);
        assert(tap(&ui,display,font,g,box.x+box.w-kl_core_ui_unit(g.width,60),box.y+box.h/2));
        assert(!kl_dav_get(inbox,(kl_dav_field)i,value,sizeof(value)) && value[0]=='1'-enabled);
        assert(!draw(&ui,font,display,g,1));
        assert(tap(&ui,display,font,g,box.x+kl_core_ui_unit(g.width,50),box.y+box.h/2));
        assert(!kl_dav_get(inbox,(kl_dav_field)i,value,sizeof(value)) && value[0]=='0'+enabled);
    }
    for(int i=0;i<2;i++) {
        tap_box(&ui,display,font,panel.rows[browse+i]);
        assert(ui.settings_page==APP_DAV_CONTENT && ui.settings_notice);
        tap_box(&ui,display,font,panel.rows[KL_DAV_SYNC_FONTS-first+i]);
    }
    assert(reading_resources_enabled(inbox) && !draw(&ui,font,display,g,1));
    save_screen("resources-options.pgm");
    app_geometry list=arrange_app(content);
    arrange_settings_home(content,&list);
    for(size_t i=0;i<=RESOURCE_ROWS;++i) {
        assert(list.rows[i].h>0 && list.rows[i].y+list.rows[i].h<=g.nav.top);
        if(i) assert(list.rows[i].y>=list.rows[i-1].y+list.rows[i-1].h);
    }

    tap_box(&ui,display,font,panel.rows[browse]);
    assert(ui.settings_page==APP_DAV_RESOURCES && !ui.resources.dictionary);
    resource_wait(&ui);
    assert(ui.resources.count==1 && !ui.resources.rows[0].installed);
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-before.pgm");
    tap_box(&ui,display,font,list.rows[1]);
    resource_wait(&ui);
    assert(ui.resources.rows[0].installed && !draw(&ui,font,display,g,1));
    save_screen("resources-after.pgm");
    tap_box(&ui,display,font,list.rows[1]);
    assert(ui.pending==IDLE);
    tap_box(&ui,display,font,resource_refresh(&list));
    resource_wait(&ui);
    assert(ui.resources.count==1 && ui.resources.rows[0].installed);
    tap_box(&ui,display,font,list.back);
    assert(ui.settings_page==APP_DAV_CONTENT && !ui.resources.rows);

    tap_box(&ui,display,font,panel.rows[browse+1]);
    assert(ui.settings_page==APP_DAV_RESOURCES && ui.resources.dictionary);
    resource_wait(&ui);
    assert(ui.resources.count==8 && !ui.resources.page);
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-dictionaries.pgm");
    tap_box(&ui,display,font,g.nav.next);
    assert(ui.resources.page==1 && ui.resources.dictionary);
    tap_box(&ui,display,font,list.rows[1]);
    resource_wait(&ui);
    assert(ui.resources.rows[RESOURCE_ROWS].installed && !draw(&ui,font,display,g,1));
    save_screen("resources-page2.pgm");
    tap_box(&ui,display,font,resource_refresh(&list));
    resource_wait(&ui);
    assert(ui.resources.page==1 && ui.resources.count==8 && ui.resources.rows[RESOURCE_ROWS].installed);
    tap_box(&ui,display,font,g.nav.previous);
    assert(!ui.resources.page);
    tap_box(&ui,display,font,list.back);
    assert(ui.settings_page==APP_DAV_CONTENT && !ui.resources.rows);
    assert(panel.back.x==0 && panel.back.h>=kl_core_ui_unit(g.width,90));
    assert(panel.back.w>=kl_core_ui_unit(g.width,230) && panel.back.w<g.width/2);
    assert(tap(&ui,display,font,g,1,panel.back.h/2) && ui.settings_page==APP_WEBDAV);
    assert(tap(&ui,display,font,g,g.width/2,panel.back.h/2) && ui.settings_page==APP_WEBDAV);
    assert(tap(&ui,display,font,g,panel.back.w-1,panel.back.h-1) && ui.settings_page==APP_SETTINGS);
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-home.pgm");
    ui.settings_page=APP_CLOSED;
    ui.view=SHELF;
    ui.columns=4;
    ui.importing=IMPORT_METHODS;
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-import.pgm");
    import_geometry popup=arrange_import(g,1);
    assert(popup.box.x>=0 && popup.box.y>=0 && popup.box.y+popup.box.h<=g.height);
    assert(popup.close.y+popup.close.h<=popup.box.y+popup.box.h);
    ui.importing=IMPORT_WIFI;
    strcpy(ui.upload_url,"http://192.0.2.10:52012");
    strcpy(ui.upload_code,"12345678");
    assert(!draw(&ui,font,display,g,1));
    save_screen("resources-wifi.pgm");
    puts("PASS WebDAV resource switches, list, pagination, downloads, refresh, return and Wi-Fi import panel");
}

static void choose_filter(library *ui,kl_core_eink *display,kl_core_font *font,
                          const char *label,const char *text) {
    geometry g=layout(display);
    tap_box(ui,display,font,arrange_source_toolbar(g).all);
    assert(ui->tools.page==SOURCE_FILTER_MENU && !draw(ui,font,display,g,1));
    if (getenv("KL_TEST_SOURCE_PICKER") && !strcmp(label,"支持登录")) save_screen("input-filters.pgm");
    int i=0;
    while (i<FILTER_CHOICES && strcmp(label,filter_choices[i].label)) ++i;
    assert(i<FILTER_CHOICES);
    tap_box(ui,display,font,source_filter_box(g,i));
    if (text) {
        assert(ui->tools.page==SOURCE_FILTER && !draw(ui,font,display,g,1));
        assert(kl_core_text_input_paste(&ui->link.entry,text)>=0);
        tap_box(ui,display,font,arrange_link(g).match);
    }
    assert(ui->tools.page==TOOLS_CLOSED && ui->tools.filter[0]);
}

static void source_filter_layout(library *ui,kl_core_eink *display,kl_core_font *font) {
    geometry g=layout(display);
    for (int i=0; i<FILTER_CHOICES; i++) {
        kl_core_ui_box a=source_filter_box(g,i);
        assert(a.x>0 && a.w>0 && a.h>0 && a.y>=g.header && a.x+a.w<=g.width && a.y+a.h<=g.height);
        for (int j=0; j<i; j++) {
            kl_core_ui_box b=source_filter_box(g,j);
            assert(a.x+a.w<=b.x || b.x+b.w<=a.x || a.y+a.h<=b.y || b.y+b.h<=a.y);
        }
    }
    const char *filters[]={"支持登录","未登录","已登录","需重新登录","按名称查找","按名称查找"};
    const char *query[]={NULL,NULL,NULL,NULL,"WeB","无匹配"};
    const int expected[]={3,1,1,1,1,0};
    const char *states[]={"","signedOut","signedIn","expired"};
    for (int i=0;i<6;i++) {
        ui->view=ui->rows.view=SOURCES;
        for (int j=0;j<4;j++) {
            char json[256];
            snprintf(json,sizeof(json),"{\"name\":\"%s%d\",\"source\":\"%d.json\",\"enabled\":%s,"
                     "\"capabilities\":[\"%s\"],\"loginStatus\":\"%s\"}", j==3?"Web":"书库",j,j,
                     j==3?"false":"true",!j?"search":j==3?"loginWeb":"loginForm",states[j]);
            assert(!parse_row(json,strlen(json),&ui->rows));
        }
        choose_filter(ui,display,font,filters[i],query[i]);
        assert(ui->rows.count==(size_t)expected[i] && !*shelf_request && !draw(ui,font,display,g,1));
        if (i>=1 && i<=3) assert(ui->rows.items[0].source[0]=='0'+i);
        if (i==3) {
            assert(tap(ui,display,font,g,g.width*65/100,g.top+g.row+g.row/2));
            assert(!ui->login && ui->notice && strstr(ui->notice,"请先启用"));
        }
        ui->notice=NULL;
        ui->tools.filter[0]=0;
        free_list(&ui->rows);
    }
    tap_box(ui,display,font,arrange_source_toolbar(g).all);
    tap_box(ui,display,font,source_filter_box(g,0));
    tap_box(ui,display,font,arrange_link(g).back);
    assert(ui->tools.page==SOURCE_FILTER_MENU);
    tap_box(ui,display,font,arrange_link(g).back);
    assert(!ui->tools.page && !ui->tools.filter[0] && !*shelf_request);
}

static void statistics_layout(kl_core_eink *display,kl_core_font *font) {
    static library ui;
    ui.state=".";
    ui.settings_page=APP_STATISTICS;
    ui.statistics_day=-1;
    ui.dav_field=-1;
    geometry g=layout(display), content=settings_viewport(g);
    app_geometry panel=arrange_app(content);
    kl_read_time reading;
    assert(!kl_read_time_get(ui.state,&reading));
    statistics_geometry stats=arrange_statistics(content,&panel,&reading);
    kl_core_ui_box chart=stats.chart, calendar=stats.calendar;
    assert(calendar.h>0 && calendar.y+calendar.h<=g.nav.top && stats.pitch>4);
    assert(chart.h>0 && chart.x+chart.w<=g.width && chart.y+chart.h<=g.nav.top);
    assert(calendar.y+calendar.h<=chart.y || calendar.x+calendar.w<=chart.x);
    kl_core_ui_box plot=statistics_plot(chart,stats.card_scale);
    assert(plot.h>0 && plot.y+plot.h<g.nav.top);
    for(int i=0;i<BARS_COUNT;++i) {
        kl_core_ui_box button=statistics_filter(chart,stats.card_scale,BAR_FILTER_WIDTH,BARS_COUNT,i);
        tap_box(&ui,display,font,button);
        assert(ui.statistics_bars==(bar_range)i && ui.statistics_bar==-1);
        assert(!draw(&ui,font,display,g,1));
        if(getenv("KL_TEST_CHARTS")) {
            const char *shots[]={"week.pgm","month.pgm","year.pgm","total.pgm"};
            save_screen(shots[i]);
        }
        read_column columns[31];
        int count=read_chart_columns(&reading,ui.statistics_bars,columns);
        for(int j=0;j<count;++j) {
            int left=plot.x+j*plot.w/count, right=plot.x+(j+1)*plot.w/count;
            tap_statistics(&ui,content,&panel,left,plot.y);
            assert(ui.statistics_bar==j);
            tap_statistics(&ui,content,&panel,right-1,plot.y+plot.h);
            assert(ui.statistics_bar==j);
        }
    }
    printf("statistics layout %dx%d passed\n",g.width,(int)display->yres);
}

static void bottom_navigation_layout(kl_core_eink *display,kl_core_font *font) {
    static library ui;
    static kl_shelf_cache cache;
    static item books[48]={{.opened=1}};
    ui.shelf_cache=&cache;
    ui.dav_field=-1;
    ui.rows=(list){.items=books,.count=48,.view=SHELF};
    ui.visible_count=ui.rows.count;
    geometry g=layout(display);
    const library_navigation *nav=&g.nav;
    assert(nav->top>=g.top+ROWS_PER_PAGE*g.row);
    assert(nav->tabs[NAV_SETTINGS].x+nav->tabs[NAV_SETTINGS].w<nav->previous.x);
    assert(nav->previous.x+nav->previous.w==nav->number.x);
    assert(nav->number.x+nav->number.w==nav->next.x);
    assert(nav->next.x+nav->next.w<=g.width && nav->next.w>=kl_core_ui_unit(g.width,84));
    assert(nav->next.y+nav->next.h==g.height);
    for(int i=0;i<NAV_COUNT;i++) {
        kl_core_ui_box b=nav->tabs[i];
        assert(b.y==nav->top && b.y+b.h==g.height && b.w>=kl_core_ui_unit(g.width,200));
        assert(tab_at(nav,b.x,b.y)==(library_tab)i);
        assert(tab_at(nav,b.x+b.w-1,b.y+b.h-1)==(library_tab)i);
        assert(tab_at(nav,b.x,nav->top-1)==NAV_COUNT);
    }
    for(int m=0;m<2;++m) for(int cols=3;cols<=6;++cols) {
        cache.list_view=cols==6;
        ui.managing=m;
        ui.columns=cache.list_view?3:cols;
        shelf_grid grid=arrange_shelf(g,&ui);
        assert(grid.pages>1 && grid.capacity>0);
        shelf_card last=card_at(grid,g.width,grid.capacity-1);
        assert(last.area.y+last.area.h<=nav->top && last.title.y+last.title.h<=nav->top);
        tap_box(&ui,display,font,nav->previous);
        assert(!ui.page);
        tap_box(&ui,display,font,nav->next);
        assert(ui.page==1 && ui.view==SHELF && !ui.settings_page);
        tap_box(&ui,display,font,nav->previous);
        assert(!ui.page);
    }
    ui.managing=0;
    cache.list_view=0;
    tap_box(&ui,display,font,nav->tabs[NAV_SETTINGS]);
    assert(ui.settings_page==APP_SETTINGS);
    geometry content=settings_viewport(g);
    app_geometry panel=arrange_app(content);
    arrange_settings_home(content,&panel);
    assert(panel.rows[SETTINGS_ROWS].y+panel.rows[SETTINGS_ROWS].h<=nav->top);
    tap_box(&ui,display,font,nav->next);
    assert(ui.settings_page==APP_SETTINGS && !ui.page);
    ui.settings_page=APP_WALLPAPER_PICK;
    ui.wallpaper_files.count=WALLPAPER_ROWS+1;
    tap_box(&ui,display,font,nav->next);
    tap_box(&ui,display,font,nav->next);
    assert(ui.wallpaper_page==1);
    tap_box(&ui,display,font,nav->previous);
    assert(!ui.wallpaper_page);
    ui.settings_page=APP_CLOSED;
    ui.view=SOURCES;
    tap_box(&ui,display,font,nav->next);
    assert(ui.page==1 && ui.view==SOURCES);
    tap_box(&ui,display,font,nav->previous);
    assert(!ui.page);
    painter p={kl_core_eink_draw_page(display),g.width,g.height,(int)display->line_length,font};
    p.c+=(size_t)kl_shelf_bar_height(g.width)*p.s;
    fill(&p,(kl_core_ui_box){0,0,p.w,p.h},255);
    if (getenv("KL_TEST_NAVIGATION")) {
        const char *names[]={"nav-shelf.pgm","nav-discover.pgm","nav-profile.pgm"};
        for (int active=0; active<NAV_COUNT; active++) {
            fill(&p,(kl_core_ui_box){0,0,p.w,p.h},255);
            assert(!draw_library_tabs(&p,g,active==NAV_SEARCH?SEARCH:SHELF,active==NAV_SETTINGS));
            if (active==NAV_SHELF) assert(!draw_library_pager(&p,nav,1,3,NULL));
            for (int i=0;i<NAV_COUNT;i++) {
                int cx=nav->tabs[i].x+nav->tabs[i].w/2;
                int y=nav->top+kl_core_ui_unit(g.width,40);
                int shade=p.c[y*p.s+cx-kl_core_ui_unit(g.width,40)];
                assert(i==active ? shade>160 && shade<230 : shade==255);
            }
            save_screen(names[active]);
        }
    }
    assert(!draw_library_tabs(&p,g,SOURCES,0));
    assert(!draw_library_pager(&p,nav,LIST_LIMIT-1,LIST_LIMIT,NULL));
    assert(kl_reader_text_width(font,"16384/16384")<=nav->number.w);
    printf("bottom navigation %dx%d passed\n",g.width,(int)display->yres);
}

void personal_shelf_layout(kl_core_eink *display,kl_core_font *font) {
    bottom_navigation_layout(display,font);
    statistics_layout(display,font);
    static library ui;
    static kl_shelf_cache cache;
    ui.program=no_network;
    ui.shelf_cache=&cache;
    ui.dav_field=-1;
    geometry g=layout(display);
    source_filter_layout(&ui,display,font);
    const char *rows[]={
        "{\"source\":\"test.json\",\"name\":\"测试书源\",\"enabled\":true,\"capabilities\":[\"search\",\"personalShelf\",\"loginForm\"]}",
        "{\"source\":\"ordinary.json\",\"name\":\"普通书源\",\"enabled\":true,\"capabilities\":[\"search\"]}"
    };
    assert(!kl_core_text_input_init(&ui.entry,"原搜索词"));
    for (int i=0;i<2;++i) {
        ui.view=ui.rows.view=SOURCES;
        assert(!parse_row(rows[i],strlen(rows[i]),&ui.rows) && ui.rows.count==1);
        assert(tap(&ui,display,font,g,g.width/4,g.top+g.row+g.row/2));
        assert(ui.view==SEARCH && ui.keyboard && !draw(&ui,font,display,g,1));
        search_geometry s=arrange_search(g,&ui);
        if (i) {
            assert(!s.personal.w && s.query.x+s.query.w==s.manage.x+s.manage.w);
            break;
        }
        kl_core_text_keyboard_layout keys;
        assert(!kl_core_text_keyboard_geometry(&ui.entry,g.width,g.nav.top,&keys));
        assert(keys.panel.y+keys.panel.h==g.nav.top && s.manage.y+s.manage.h<=keys.panel.y);
        assert(s.personal.w>0 && s.personal.h>0 && s.personal.y==s.query.y &&
               s.personal.x>s.query.x+s.query.w && s.personal.x+s.personal.w==s.manage.x+s.manage.w &&
               s.personal.y+s.personal.h<=keys.panel.y);
        assert(tap(&ui,display,font,g,s.personal.x+s.personal.w/2,s.personal.y+s.personal.h/2));
        assert(ui.view==RESULTS && ui.search_personal && ui.pending==FIND);
        for (int page=1;page<=2;++page) {
            if (page==2) search_page(&ui,page);
            char value[64];
            long requested;
            size_t n=strlen(shelf_request);
            assert(!kl_core_json_str(shelf_request,n,"op",value,sizeof(value)) && !strcmp(value,"personal_shelf"));
            assert(!kl_core_json_str(shelf_request,n,"source",value,sizeof(value)) && !strcmp(value,"test.json"));
            assert(!strstr(shelf_request,"\"key\""));
            assert(!kl_core_json_int(shelf_request,n,"page",&requested) && requested==page);
            *shelf_request=0;
            char first[]="{\"ok\":true,\"result\":{\"total\":1,\"successful\":1,\"books\":["
                         "{\"name\":\"先前书目\",\"source\":\"test.json\",\"sourceName\":\"测试书源\","
                         "\"bookUrl\":\"https://example.invalid/book\"}]}}";
            char expired[]="{\"ok\":true,\"result\":{\"total\":1,\"failed\":1,\"loginRequired\":1,\"books\":[]}}";
            kl_worker reply={.reply=page==1 ? first : expired};
            reply.length=strlen(reply.reply);
            assert(!receive_search(&reply,&ui));
            cancel(&ui);
            if (page==1) assert(ui.rows.count==1 && ui.search_page==1 && can_search_more(&ui));
        }
        assert(!ui.rows.count && !ui.search_page && !can_search_more(&ui) && personal_login_action(&ui));
        assert(!draw(&ui,font,display,g,1));
        back(&ui);
        assert(ui.view==SEARCH && !ui.search_personal && !strcmp(ui.entry.text,"原搜索词"));
        assert(tap(&ui,display,font,g,s.reset.x+s.reset.w/2,s.reset.y+s.reset.h/2));
        assert(!*ui.source && !arrange_search(g,&ui).personal.w);
    }
    show(&ui,RESULTS);
    const char *summaries[]={
        "{\"result\":{\"total\":1,\"successful\":1,\"failed\":0}}",
        "{\"result\":{\"total\":1,\"failed\":1,\"rateLimited\":1}}",
        "{\"result\":{\"total\":2,\"failed\":2,\"loginRequired\":1}}",
        "{\"result\":{\"total\":1,\"failed\":1,\"loginRequired\":1}}"
    };
    ui.selected_rules=SOURCE_LOGIN;
    for (size_t i=0;i<4;i++) {
        show(&ui,RESULTS);
        ui.search_requested=1;
        ui.pending=FIND;
        search_summary(&ui,summaries[i],strlen(summaries[i]),0);
        cancel(&ui);
        assert(search_login_action(&ui)==(i==3));
    }
    assert(!draw(&ui,font,display,g,1));
    finish_library_login(&ui,KL_LOGIN_CANCEL);
    assert(search_login_action(&ui) && !*shelf_request);
    const char result[]="{\"name\":\"先前书目\",\"source\":\"ordinary.json\",\"sourceName\":\"普通书源\","
                        "\"bookUrl\":\"https://example.invalid/public\"}";
    ui.rows.view=RESULTS;
    assert(!parse_row(result,strlen(result),&ui.rows) && ui.rows.count==1);
    assert(!ui.rows.items[0].last_chapter);
    ui.search_page=1;
    ui.search_requested=2;
    ui.search_page_start=ui.rows.count;
    const char *blocked[]={summaries[1],summaries[3],"{\"result\":{\"total\":1,\"failed\":1,\"verificationRequired\":1}}",
                           "{\"result\":{\"total\":1,\"failed\":1,\"loginCheckFailed\":1}}",summaries[3]};
    for (size_t i=0;i<5;i++) {
        ui.selected_rules=i==1?0:i==3?SOURCE_WEB_LOGIN:SOURCE_LOGIN;
        ui.pending=FIND;
        search_summary(&ui,blocked[i],strlen(blocked[i]),0);
        cancel(&ui);
        assert(search_login_action(&ui)==(i>=3) && !can_retry_batch(&ui) && can_search_more(&ui));
    }
    kl_core_ui_box paged=search_login_button(&ui,g);
    assert(paged.x>0 && paged.x+paged.w<=g.width && paged.y>=g.header && paged.y+paged.h<=g.top);
    assert(!draw(&ui,font,display,g,1));
    finish_library_login(&ui,KL_LOGIN_CANCEL);
    assert(!*shelf_request && ui.rows.count==1 && ui.search_retry==2);
    finish_library_login(&ui,KL_LOGIN_SUCCESS);
    assert(ui.pending==FIND && strstr(shelf_request,"\"page\":2") && strstr(shelf_request,"原搜索词"));
    assert(ui.rows.count==1 && ui.search_page_start==1 && !ui.search_offer_login);
    *shelf_request=0;
    const char mixed[]="{\"result\":{\"books\":["
        "{\"source\":\"ordinary.json\",\"sourceName\":\"普通书源\",\"name\":\"先前书目\","
        "\"bookUrl\":\"https://example.invalid/public\"},"
        "{\"source\":\"ordinary.json\",\"sourceName\":\"普通书源\",\"name\":\"先前书目\","
        "\"author\":\"长长长长长长长长长长长长长长长长长长长长长长长长的作者名\","
        "\"lastChapter\":\"另一个平台 · 很长很长很长很长很长很长很长很长很长很长很长的标题\","
        "\"bookUrl\":\"https://example.invalid/second\"}]}}";
    assert(!merge_search_books(&ui,mixed,strlen(mixed)) && ui.rows.count==2);
    assert(!merge_search_books(&ui,mixed,strlen(mixed)) && ui.rows.count==2);
    assert(!ui.rows.items[0].last_chapter && ui.rows.items[1].last_chapter);
    cancel(&ui);
    item retained={.source=ui.rows.items[1].source,.url=ui.rows.items[1].url};
    assert(!cache.rows.count && !cache.rows.items);
    cache.rows.items=&retained;
    cache.rows.count=1;
    assert(!result_on_shelf(&ui,&ui.rows.items[0]) && result_on_shelf(&ui,&ui.rows.items[1]));
    assert(!draw(&ui,font,display,g,1));
    retained.cloud_only=1;
    assert(!result_on_shelf(&ui,&ui.rows.items[1]));
    cache.rows.items=NULL;
    cache.rows.count=0;
    show(&ui,RESULTS);
    ui.source[0]=0;
    ui.search_requested=1;
    ui.pending=FIND;
    search_summary(&ui,summaries[3],strlen(summaries[3]),0);
    cancel(&ui);
    assert(!search_login_action(&ui));
    ui.accounts=(search_accounts){.total=9,.count=8};
    ui.search_retry=1;
    strcpy(ui.search_resume,"cursor");
    ui.notice=ui.results_notice;
    kl_core_ui_box picker=accounts_button(g),last=account_row(g,7);
    assert(can_login_results(&ui) && picker.x>0 && picker.x+picker.w<g.retry.x &&
           picker.y>=g.header && picker.y+picker.h<=g.top && last.y+last.h<=g.nav.top);
    assert(tap(&ui,display,font,g,picker.x+picker.w/2,picker.y+picker.h/2) && ui.accounts.open);
    assert(!draw(&ui,font,display,g,1));
    back(&ui);
    assert(!ui.accounts.open && ui.view==RESULTS && can_login_results(&ui));
    ui.accounts=(search_accounts){0};
    ui.search_resume[0]=0;
    char intro[120]="";
    const char description[]="{\"result\":{\"intro\":\"&nbsp;\\r\\n✨ 引言?\\n\\u200b\\n甲&nbsp;乙！\"}}";
    read_intro(description,strlen(description),intro,sizeof(intro));
    assert(!strcmp(intro,"引言?\n甲 乙！"));
    ui.view=DETAIL;
    strcpy(ui.book_title,"海岛来信");
    strcpy(ui.book_source,"test.json");
    strcpy(ui.book_url,"https://example.invalid/book");
    ui.detail_offer_login=1;
    search_book_panel panel=arrange_search_book(g,&ui);
    assert(panel.retry.w>0 && panel.login.w>0 && panel.retry.x+panel.retry.w<panel.login.x &&
           panel.login.x+panel.login.w<g.width && panel.login.y+panel.login.h<g.nav.top &&
           panel.intro.h>0 && panel.intro.y+panel.intro.h<panel.retry.y);
    assert(!draw(&ui,font,display,g,1));
    finish_library_login(&ui,KL_LOGIN_CANCEL);
    assert(ui.view==DETAIL && ui.detail_offer_login && !*shelf_request);
    assert(tap(&ui,display,font,g,panel.retry.x+panel.retry.w/2,panel.retry.y+panel.retry.h/2));
    assert(ui.pending==GET_DETAIL && !ui.detail_offer_login && strstr(shelf_request,"\"from_search\":false") &&
           strstr(shelf_request,"\"shelf_first\":true"));
    cancel(&ui);
    *shelf_request=0;
    panel=arrange_search_book(g,&ui);
    assert(panel.retry.w && !panel.login.w);
    strcpy(ui.book_toc,"https://example.invalid/toc");
    panel=arrange_search_book(g,&ui);
    assert(!panel.retry.w && !panel.login.w);
    assert(panel.intro.h>0 && panel.intro.y+panel.intro.h<panel.add.y &&
           panel.add.x+panel.add.w<panel.download.x &&
           panel.download.x+panel.download.w<panel.read.x &&
           panel.read.x+panel.read.w<g.width && panel.read.y+panel.read.h<g.nav.top);
    assert(!draw(&ui,font,display,g,1));
    assert(tap(&ui,display,font,g,panel.download.x+panel.download.w/2,panel.download.y+panel.download.h/2));
    assert(ui.pending==ADD && ui.after_add==ADD_DOWNLOAD && strstr(shelf_request,"add_book"));
    cancel(&ui);
    *shelf_request=0;
    strcpy(ui.added_id,"11111111111111111111111111111111");
    strcpy(ui.added_binding,"22222222222222222222222222222222");
    ui.book_opened=1;
    assert(!draw(&ui,font,display,g,1));
    tap_box(&ui,display,font,panel.add);
    assert(ui.pending==GET_DETAIL && strstr(shelf_request,"\"shelf_first\":false") && *ui.book_toc);
    cancel(&ui);
    *shelf_request=0;
    tap_box(&ui,display,font,panel.read);
    assert(ui.pending==ADD && ui.after_add==ADD_OPEN && strstr(shelf_request,"\"existing\"") &&
           strstr(shelf_request,ui.added_id) && strstr(shelf_request,ui.added_binding) && !strstr(shelf_request,"add_book"));
    cancel(&ui);
    *shelf_request=0;
    search_shelf_changed(&ui);
    assert(ui.view==RESULTS && !*ui.added_id && !*ui.added_binding && !*ui.book_toc);
    shelf_list_panel list=arrange_downloads(g);
    kl_download_task task={.state=KL_DOWNLOAD_FAILED,.error="SOURCE_LOGIN_CHECK_FAILED"};
    assert(list.capacity);
    for (size_t i=0;i<list.capacity;++i) {
        download_controls buttons=arrange_download_controls(list,g.width,i,&task);
        assert(buttons.action.x>list.list.x+list.list.w/2 && buttons.action.w>0 &&
               buttons.action.x+buttons.action.w<buttons.login.x && buttons.login.w>0 &&
               buttons.login.x+buttons.login.w<=list.list.x+list.list.w &&
               buttons.login.y>=list.list.y+(int)i*list.row &&
               buttons.login.y+buttons.login.h<=list.list.y+(int)(i+1)*list.row);
    }
    strcpy(task.error,"NETWORK_FAILED");
    assert(!arrange_download_controls(list,g.width,0,&task).login.w);
    strcpy(task.error,"RATE_LIMITED");
    assert(!kl_download_needs_login(&task));
    char denied[]="{\"errorCode\":\"SOURCE_LOGIN_REQUIRED\",\"offerLogin\":false}";
    kl_worker no_login={.reply=denied,.length=strlen(denied)};
    kl_book_read_error(&no_login,task.error,sizeof(task.error));
    assert(!strcmp(task.error,"SOURCE_LOGIN_UNAVAILABLE") && !kl_download_needs_login(&task));
    assert(!arrange_download_controls(list,g.width,0,&task).login.w);
    strcpy(task.error,"SOURCE_LOGIN_REQUIRED");
    task.state=KL_DOWNLOAD_CANCELLED;
    assert(!kl_download_needs_login(&task));
    group_geometry refresh=arrange_catalog(g,&ui.catalog,1);
    kl_core_ui_box retry=refresh.controls[0];
    assert(refresh.box.x>=0 && refresh.box.y>=0 && refresh.box.x+refresh.box.w<=g.width &&
           refresh.box.y+refresh.box.h<=g.height && refresh.rows[3].y+refresh.rows[3].h<retry.y &&
           retry.x+retry.w<refresh.controls[3].x && retry.w==refresh.controls[3].w && refresh.secondary[2].w>0);
    item candidates[]={
        {.source="b",.catalog_login=1}, {.source="a",.catalog_login=1},
        {.source="b",.catalog_login=1}, {.source="c",.catalog_login=1},
    };
    ui.rows.items=candidates;
    ui.rows.count=4;
    ui.catalog=(shelf_refresh){.visible=1,.end=4};
    for (int i=0;i<4;i++) {
        catalog_accounts choices=catalog_choices(&ui);
        assert(choices.active && choices.active->source[0]=="bcab"[i] && choices.other);
        assert(choices.count==(i%3==0 ? 2 : 1));
        tap_catalog_panel(&ui,g,refresh.secondary[2].x+2,refresh.secondary[2].y+2);
    }
    ui.catalog.stopping=1;
    assert(!catalog_choices(&ui).active);
    ui.rows.items=NULL;
    ui.rows.count=0;
    ui.catalog=(shelf_refresh){0};
    puts("personal shelf layout, scoped search and download controls passed");
}

static library *phone_library;

static void wait_library(library *ui) {
    for (int i=0;i<6000 && ui->pending!=IDLE;++i) {
        poll(NULL,0,10);
        receipt(ui);
    }
    assert(ui->pending==IDLE);
}

static void clear_source_filter(library *ui,kl_core_eink *display,kl_core_font *font) {
    tap_box(ui,display,font,arrange_source_toolbar(layout(display)).all);
    assert(ui->pending==GET_SOURCES && !ui->tools.filter[0]);
    wait_library(ui);
    assert(ui->rows.count==12 && ui->page==0);
}

static void pick_source_before_login(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    geometry g=layout(display);
    assert(ui->rows.count==12);
    tap_box(ui,display,font,g.nav.next);
    assert(ui->page==1);
    choose_filter(ui,display,font,"支持登录",NULL);
    assert(ui->pending==IDLE && ui->rows.count==2 && !ui->page);
    assert(!draw(ui,font,display,g,1));
    save_screen("input-accounts.pgm");
    // The old row editor is hidden. A tap above the centered toggle must
    // neither edit nor silently disable a source.
    assert(tap(ui,display,font,g,7*g.width/8,g.top+g.row+g.row/8));
    assert(ui->tools.page==TOOLS_CLOSED && ui->pending==IDLE &&
           ui->view==SOURCES && !ui->login);
    source_toolbar bar=arrange_source_toolbar(g);
    tap_box(ui,display,font,bar.manage);
    tap_box(ui,display,font,bar.all);
    assert(ui->source_selected==2 && ui->rows.items[0].selected && ui->rows.items[1].selected);
    tap_box(ui,display,font,g.nav.back);
    assert(!ui->source_selected && ui->source_mode==SOURCE_BROWSE);
    clear_source_filter(ui,display,font);
    choose_filter(ui,display,font,"按分组查找","海边");
    wait_library(ui);
    assert(ui->rows.count==10);
    clear_source_filter(ui,display,font);
    choose_filter(ui,display,font,"按名称查找","书山");
    assert(ui->pending==IDLE && ui->rows.count==1 && !strcmp(ui->rows.items[0].source,source));
    assert(!draw(ui,font,display,g,1));
    save_screen("input-name.pgm");
    clear_source_filter(ui,display,font);
    choose_filter(ui,display,font,"未登录",NULL);
    assert(ui->pending==IDLE && ui->rows.count==2);
}

static void pick_source_after_login(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    geometry g=layout(display);
    tap_box(ui,display,font,arrange_search(g,ui).manage);
    wait_library(ui);
    assert(ui->view==SOURCES && !ui->tools.filter[0] && ui->rows.count==12);
    choose_filter(ui,display,font,"按分组查找","海边");
    wait_library(ui);
    assert(ui->rows.count==10 && !strcmp(ui->source,source));
    clear_source_filter(ui,display,font);
    choose_filter(ui,display,font,"已登录",NULL);
    assert(ui->rows.count==1 && !strcmp(ui->rows.items[0].source,source));
    assert(ui->rows.items[0].account==ACCOUNT_SIGNED_IN && !draw(ui,font,display,g,1));
    save_screen("input-signed-in.pgm");
    assert(tap(ui,display,font,g,g.width/4,g.top+g.row+g.row/2));
    assert(!ui->login && ui->view==SEARCH && !strcmp(ui->source,source));
    puts("source filters, batch selection and signed-in search after phone stopped passed");
}

static void submit_search(library *ui,kl_core_eink *display,kl_core_font *font) {
    geometry g=layout(display);
    kl_core_text_keyboard_layout keys;
    assert(kl_core_text_input_paste(&ui->entry,"海岛")>=0);
    assert(!kl_core_text_keyboard_geometry(&ui->entry,g.width,g.nav.top,&keys));
    assert(tap(ui,display,font,g,keys.submit.x+keys.submit.w/2,keys.submit.y+keys.submit.h/2));
    assert(ui->view==RESULTS && ui->pending==FIND);
}

void run_download(kl_downloads *queue,kl_download_task *task) {
    for (int i=0;i<6000 && (task->state==KL_DOWNLOAD_QUEUED || task->state==KL_DOWNLOAD_ACTIVE);++i) {
        kl_download_poll(queue,1);
        poll(NULL,0,10);
    }
}

static void wait_catalog(library *ui) {
    for (int i=0;i<6000 && ui->catalog.worker.pid;i++) {
        poll(NULL,0,10);
        poll_catalog_refresh(ui);
    }
    assert(ui->catalog.visible && !ui->catalog.worker.pid && ui->catalog.checked==ui->catalog.total);
    wait_library(ui);
}

static kl_login *login_from_catalog(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    static kl_auto_sync sync;
    ui->auto_sync=&sync;
    ui->columns=3;
    ui->progress="progress";
    assert(!mkdir(ui->progress,0700));
    *ui->downloads=(kl_downloads){.program=ui->program,.state=ui->state,.progress=ui->progress};
    show(ui,SHELF);
    wait_library(ui);
    assert(ui->rows.count==9);
    geometry g=layout(display);
    int single=getenv("KL_TEST_CATALOG_SINGLE")!=NULL;
    kl_core_ui_box start;
    if (single) {
        item *book=NULL;
        for (size_t i=0;i<ui->rows.count;i++)
            if (!strcmp(ui->rows.items[i].name,"临海小记")) book=&ui->rows.items[i];
        assert(book && book->skip_shelf_refresh);
        open_shelf_details(ui,book);
        wait_library(ui);
        kl_core_ui_box manage=detail_panel(g,1,ui).manage;
        assert(tap(ui,display,font,g,manage.x+manage.w/2,manage.y+manage.h/2) && ui->detail_manage);
        start=arrange_detail_management(g,ui).rows[DETAIL_REFRESH];
    } else {
        kl_core_ui_box more=arrange_shelf(g,ui).more;
        assert(tap(ui,display,font,g,more.x+more.w/2,more.y+more.h/2) && ui->shelf_panel==SHELF_PANEL_MORE);
        start=arrange_group_rows(g,SHELF_MORE_ROWS).rows[0];
    }
    assert(tap(ui,display,font,g,start.x+start.w/2,start.y+start.h/2) && ui->catalog.worker.pid);
    assert(!catalog_choices(ui).active);
    wait_catalog(ui);
    assert(ui->catalog.single==single && ui->catalog.total==(single?1:8) &&
           ui->catalog.failed==(single?1:7) && ui->catalog.updated==!single && ui->catalog.skipped==!single);
    group_geometry panel=arrange_catalog(g,&ui->catalog,1);
    catalog_accounts choices=catalog_choices(ui);
    assert(choices.active && !!choices.other==!single);
    if (!single) {
        assert(ui->catalog.limited);
        kl_core_ui_box change=panel.secondary[2];
        for (int i=0;i<2;++i) {
            const item *first=choices.active;
            assert(tap(ui,display,font,g,change.x+change.w/2,change.y+change.h/2));
            choices=catalog_choices(ui);
            assert(choices.active && choices.active!=first);
            if (!strcmp(choices.active->source,source)) break;
        }
    }
    assert(!strcmp(choices.active->source,source) && !strcmp(choices.active->source_name,"灯塔书库"));
    assert(choices.count==(single?1:3) && !draw(ui,font,display,g,1));
    save_screen("input-expired.pgm");
    kl_core_ui_box login=panel.controls[0];
    int x=login.x+login.w/2,y=login.y+login.h/2;
    assert(tap(ui,display,font,g,x,y) && ui->login);
    finish_library_login(ui,KL_LOGIN_CANCEL);
    assert(!ui->login && !ui->catalog.worker.pid && catalog_choices(ui).active==choices.active);
    assert(tap(ui,display,font,g,x,y) && ui->login);
    phone_library=ui;
    kl_login *d=ui->login;
    ui->login=NULL;
    return d;
}

static void catalog_after_login(library *ui,kl_core_eink *display,kl_core_font *font) {
    int single=ui->catalog.single;
    finish_library_login(ui,KL_LOGIN_SUCCESS);
    assert(!ui->login && ui->catalog.worker.pid);
    wait_catalog(ui);
    assert(ui->catalog.retry_total==(single?1:3) && ui->catalog.retry_index==ui->catalog.retry_total);
    assert(ui->catalog.total==(single?1:7) && ui->catalog.failed==(single?0:4) && ui->catalog.skipped==(single?0:2) &&
           ui->catalog.updated==(single?1:3) && ui->catalog.added==ui->catalog.updated);
    catalog_accounts left=catalog_choices(ui);
    assert(left.count==!single && !left.other);
    if (!single) assert(left.active && !strcmp(left.active->source_name,"远方书库"));
    geometry g=layout(display);
    assert(!draw(ui,font,display,g,1));
    save_screen("input-resumed.pgm");
    kl_core_ui_box close=arrange_catalog(g,&ui->catalog,left.active!=NULL).controls[3];
    assert(tap(ui,display,font,g,close.x+close.w/2,close.y+close.h/2));
    assert(!ui->catalog.visible && !catalog_choices(ui).active && ui->view==SHELF);
    if (single) {
        assert(ui->detail_manage && ui->detail_book->unread_chapters==1 && ui->detail_total==2);
        close_shelf_details(ui);
    }
    kl_download_close(ui->downloads);
    free_list(&ui->rows);
    free(ui->tiles);
    puts("catalog login and retry passed");
}

static kl_login *login_from_download(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    static kl_auto_sync sync;
    ui->auto_sync=&sync;
    ui->progress="progress";
    assert(!mkdir(ui->progress,0700));
    kl_downloads *queue=ui->downloads;
    *queue=(kl_downloads){.program=ui->program,.state=ui->state,.progress=ui->progress};
    show(ui,SHELF);
    wait_library(ui);
    assert(ui->rows.count==2);
    size_t index=!strcmp(ui->rows.items[0].name,"临海小记")?0:1;
    kl_download_ref book=download_ref(&ui->rows.items[index]);
    assert(!strcmp(book.title,"临海小记") && !strcmp(book.source,source));
    kl_download_task *task=kl_download_track(queue,book,1);
    assert(task && !kl_download_start(queue,task));
    run_download(queue,task);
    assert(kl_download_needs_login(task) && task->done==1 && task->total==2);
    kl_download_close(queue);
    *queue=(kl_downloads){.program=ui->program,.state=ui->state,.progress=ui->progress};
    open_downloads(ui,0);
    assert(queue->count==1);
    task=queue->tasks;
    assert(kl_download_needs_login(task) && task->done==1 && task->total==2);
    geometry g=layout(display);
    assert(!draw(ui,font,display,g,1));
    save_screen("input-expired.pgm");
    download_controls buttons=arrange_download_controls(arrange_downloads(g),g.width,0,task);
    int x=buttons.login.x+buttons.login.w/2,y=buttons.login.y+buttons.login.h/2;
    assert(tap(ui,display,font,g,x,y) && ui->login);
    finish_library_login(ui,KL_LOGIN_CANCEL);
    assert(!ui->login && !*ui->download_login_id && ui->downloads_open && kl_download_needs_login(task) && task->done==1);
    assert(tap(ui,display,font,g,x,y) && ui->login);
    /* A task may move while the dialog is up. Only the original binding should resume. */
    kl_download_task *other=kl_download_track(queue,download_ref(&ui->rows.items[1-index]),1);
    assert(other && queue->count==2);
    other->state=KL_DOWNLOAD_FAILED;
    strcpy(other->error,"SOURCE_LOGIN_REQUIRED");
    kl_download_task tmp=queue->tasks[0];
    queue->tasks[0]=*other;
    *other=tmp;
    phone_library=ui;
    kl_login *login=ui->login;
    ui->login=NULL;
    return login;
}

static void start_global_search(library *ui,kl_core_eink *display,kl_core_font *font) {
    static kl_auto_sync sync;
    ui->auto_sync=&sync;
    assert(!kl_core_text_input_init(&ui->entry,""));
    show(ui,SEARCH);
    submit_search(ui,display,font);
    wait_library(ui);
}

static kl_login *login_from_results(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    start_global_search(ui,display,font);
    geometry g=layout(display);
    assert(!ui->source[0] && ui->rows.count==1 && strcmp(ui->rows.items[0].source,source));
    assert(can_login_results(ui) && !draw(ui,font,display,g,1));
    save_screen("input-multi.pgm");
    kl_core_ui_box button=accounts_button(g);
    assert(tap(ui,display,font,g,button.x+button.w/2,button.y+button.h/2));
    if (getenv("KL_TEST_MULTI_MANY")) {
        assert(ui->accounts.open && ui->accounts.count==8 && ui->accounts.total==9);
        assert(!draw(ui,font,display,g,1));
        save_screen("input-choices.pgm");
        page(ui,g,1);
        wait_library(ui);
        assert(ui->accounts.offset==8 && ui->accounts.count==1 && ui->rows.count==1);
        assert(!draw(ui,font,display,g,1));
        save_screen("input-last-source.pgm");
        button=account_row(g,0);
        assert(tap(ui,display,font,g,button.x+button.w/2,button.y+button.h/2));
    }
    assert(ui->login && ui->accounts.selected==1 && !strcmp(ui->accounts.rows[0].source,source));
    finish_library_login(ui,KL_LOGIN_CANCEL);
    assert(ui->view==RESULTS && !ui->login && ui->pending==IDLE && ui->rows.count==1 && !ui->accounts.selected);
    assert(tap(ui,display,font,g,button.x+button.w/2,button.y+button.h/2) && ui->login);
    phone_library=ui;
    kl_login *login=ui->login;
    ui->login=NULL;
    return login;
}

static kl_login *login_from_detail(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    start_global_search(ui,display,font);
    geometry g=layout(display);
    assert(!ui->source[0] && ui->rows.count==2);
    assert(!strcmp(ui->rows.items[0].name,ui->rows.items[1].name));
    size_t index=!strcmp(ui->rows.items[0].source,source)?0:1;
    assert(!draw(ui,font,display,g,1));
    save_screen("input-results.pgm");
    assert(tap(ui,display,font,g,g.width/3,g.top+(int)index*g.row+g.row/2));
    wait_library(ui);
    assert(ui->view==DETAIL && !strcmp(ui->book_source,source) && !ui->book_toc[0] &&
           ui->detail_offer_login && !strcmp(ui->book_title,"海岛来信"));
    assert(!draw(ui,font,display,g,1));
    save_screen("input-detail-login.pgm");
    search_book_panel panel=arrange_search_book(g,ui);
    int x=panel.login.x+panel.login.w/2,y=panel.login.y+panel.login.h/2;
    assert(tap(ui,display,font,g,x,y) && ui->login);
    finish_library_login(ui,KL_LOGIN_CANCEL);
    assert(ui->view==DETAIL && !ui->login && ui->pending==IDLE && !ui->selection->id[0]);
    assert(tap(ui,display,font,g,panel.retry.x+panel.retry.w/2,panel.retry.y+panel.retry.h/2));
    assert(ui->pending==GET_DETAIL);
    wait_library(ui);
    assert(ui->detail_offer_login && !ui->book_toc[0] && !ui->added_id[0]);
    assert(tap(ui,display,font,g,x,y) && ui->login);
    phone_library=ui;
    kl_login *login=ui->login;
    ui->login=NULL;
    return login;
}

static void phone_detail_read(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    geometry g=layout(display);
    assert(ui->pending==GET_DETAIL && !ui->detail_offer_login);
    wait_library(ui);
    assert(ui->view==DETAIL && !strcmp(ui->book_title,"海岛来信") && *ui->book_toc && !*ui->added_id);
    assert(!ui->source[0] && !strcmp(ui->book_source,source) && !strcmp(ui->entry.text,"海岛"));
    assert(!draw(ui,font,display,g,1));
    save_screen("input-detail.pgm");
    search_book_panel panel=arrange_search_book(g,ui);
    assert(!panel.login.w && !panel.retry.w);
    int x=panel.read.x+panel.read.w/2,y=panel.read.y+panel.read.h/2;
    assert(tap(ui,display,font,g,x,y) && ui->pending==ADD);
    assert(tap(ui,display,font,g,x,y) && ui->pending==ADD);
    wait_library(ui);
    assert(ui->added_id[0] && !strcmp(ui->selection->source,source) && !strcmp(ui->selection->id,ui->added_id));
    render_test_book(ui->selection,KL_CONTENT_READ);
    back(ui);
    assert(ui->view==RESULTS && ui->rows.count==2 && !strcmp(ui->entry.text,"海岛"));
    free_list(&ui->rows);
    puts("detail login and online reading passed");
}

static void revisit_download(library *ui,kl_core_eink *display,kl_core_font *font,kl_download_task *task) {
    /* Simulate a previous reader visit, keeping the download task alive. */
    char cmd[160];
    int n=snprintf(cmd,sizeof(cmd),"{\"op\":\"mark_book_opened\",\"id\":\"%s\",\"binding\":\"%s\"}",
                   ui->added_id,ui->added_binding);
    kl_worker job={0};
    assert(n>0 && (size_t)n<sizeof(cmd) && !kl_worker_start(&job,ui->program,ui->state,cmd,n));
    int result=0,ok=0;
    for (int i=0;i<600 && !(result=kl_worker_poll(&job));++i) poll(NULL,0,50);
    assert(result==1 && !kl_core_json_bool(job.reply,job.length,"ok",&ok) && ok);
    kl_worker_close(&job);
    geometry g=layout(display);
    tap_box(ui,display,font,g.nav.back);
    assert(ui->view==RESULTS && ui->rows.count==2);
    assert(!result_on_shelf(ui,&ui->rows.items[0]) && result_on_shelf(ui,&ui->rows.items[1]));
    assert(!draw(ui,font,display,g,1));
    save_screen("input-existing-list.pgm");
    ui->auto_sync->returned_to_shelf=0;
    assert(tap(ui,display,font,g,g.width/3,g.top+g.row+g.row/2) && ui->pending==GET_DETAIL);
    wait_library(ui);
    assert(ui->view==DETAIL && ui->book_opened && *ui->book_toc && search_book_task(ui)==task);
    assert(!draw(ui,font,display,g,1));
    save_screen("input-existing-detail.pgm");
    tap_box(ui,display,font,arrange_search_book(g,ui).download);
    assert(ui->downloads_open && ui->pending==IDLE && ui->downloads->count==1 && kl_download_saved(task));
    close_downloads(ui);
}

static void phone_search_download(library *ui,kl_core_eink *display,kl_core_font *font,const char *source) {
    static kl_auto_sync sync;
    ui->auto_sync=&sync;
    ui->progress="progress";
    assert(!mkdir(ui->progress,0700));
    kl_downloads *queue=ui->downloads;
    *queue=(kl_downloads){.program=ui->program,.state=ui->state,.progress=ui->progress};
    geometry g=layout(display);
    if (ui->view==SEARCH) submit_search(ui,display,font);
    assert(ui->view==RESULTS && ui->pending==FIND && !strcmp(ui->entry.text,"海岛"));
    wait_library(ui);
    int paged=getenv("KL_TEST_PAGE_LOGIN")!=NULL;
    int mixed=getenv("KL_TEST_MIXED_SITES")!=NULL;
    size_t index=paged?ROWS_PER_PAGE:(size_t)mixed;
    assert(ui->rows.count==index+1 && !strcmp(ui->rows.items[index].source,source));
    if (mixed) {
        const item *a=&ui->rows.items[0], *b=&ui->rows.items[1];
        assert(!strcmp(a->name,b->name) && !strcmp(a->author,b->author) && strcmp(a->url,b->url));
        assert(a->last_chapter && !strcmp(a->last_chapter,"灯塔书库 · 第1章 港湾"));
        assert(b->last_chapter && !strcmp(b->last_chapter,"番茄小说 · 第2章 灯塔"));
    }
    assert(ui->page==(size_t)paged && ui->search_page==1+paged && !ui->search_retry && !search_login_action(ui));
    if (paged) {
        assert(!strcmp(ui->rows.items[0].name,"海岛纪事1") && !strcmp(ui->rows.items[index].name,"海岛来信"));
        assert(tap(ui,display,font,g,g.nav.previous.x+g.nav.previous.w/2,g.nav.previous.y+g.nav.previous.h/2));
        assert(!ui->page && ui->pending==IDLE);
        assert(tap(ui,display,font,g,g.nav.next.x+g.nav.next.w/2,g.nav.next.y+g.nav.next.h/2));
        assert(ui->page==1 && ui->pending==IDLE);
    }
    assert(!draw(ui,font,display,g,1));
    save_screen("input-results.pgm");
    assert(tap(ui,display,font,g,g.width/3,g.top+mixed*g.row+g.row/2));
    assert(ui->view==DETAIL && ui->pending==GET_DETAIL);
    wait_library(ui);
    assert(!strcmp(ui->book_title,"海岛来信") && *ui->book_toc && !*ui->added_id);
    assert(!strcmp(ui->book_intro,paged?"灯塔书库的版本":"源站：番茄小说\n灯塔上的来信"));
    assert(!draw(ui,font,display,g,1));
    save_screen("input-detail.pgm");
    search_book_panel panel=arrange_search_book(g,ui);
    int x=panel.download.x+panel.download.w/2,y=panel.download.y+panel.download.h/2;
    assert(tap(ui,display,font,g,x,y) && ui->pending==ADD);
    assert(tap(ui,display,font,g,x,y) && ui->pending==ADD && !queue->count);
    wait_library(ui);
    assert(ui->downloads_open && queue->count==1 && !ui->selection->id[0]);
    kl_download_task *task=search_book_task(ui);
    assert(task && task->state==KL_DOWNLOAD_QUEUED && !strcmp(task->source,source));
    assert(!draw(ui,font,display,g,1));
    shelf_list_panel list=arrange_downloads(g);
    kl_core_ui_box action=download_action(list,g.width,0);
    assert(tap(ui,display,font,g,action.x+action.w/2,action.y+action.h/2) && task->state==KL_DOWNLOAD_CANCELLED);
    assert(tap(ui,display,font,g,action.x+action.w/2,action.y+action.h/2) && task->state==KL_DOWNLOAD_QUEUED);
    run_download(queue,task);
    assert(!draw(ui,font,display,g,1));
    save_screen("input-download.pgm");
    assert(kl_download_saved(task) && task->done==2 && task->total==2);
    assert(tap(ui,display,font,g,list.back.x+list.back.w/2,list.back.y+list.back.h/2));
    assert(!ui->downloads_open && ui->view==DETAIL && !draw(ui,font,display,g,1));
    save_screen("input-added.pgm");
    assert(tap(ui,display,font,g,x,y) && ui->downloads_open && ui->pending==IDLE);
    assert(queue->count==1 && kl_download_saved(task));
    close_downloads(ui);
    if (getenv("KL_TEST_SHELF_EDITION")) revisit_download(ui,display,font,task);
    kl_download_close(queue);
    *queue=(kl_downloads){.program=ui->program,.state=ui->state,.progress=ui->progress};
    assert(tap(ui,display,font,g,x,y) && ui->pending==ADD);
    wait_library(ui);
    assert(queue->count==1 && kl_download_saved(search_book_task(ui)));
    close_downloads(ui);
    assert(tap(ui,display,font,g,panel.read.x+panel.read.w/2,panel.read.y+panel.read.h/2));
    wait_library(ui);
    assert(!strcmp(ui->selection->id,ui->added_id) && !strcmp(ui->selection->binding,ui->added_binding));
    if (getenv("KL_TEST_SHELF_EDITION")) assert(!sync.returned_to_shelf);
    kl_download_close(queue);
    free_list(&ui->rows);
    render_test_book(ui->selection,KL_CONTENT_OFFLINE_OPEN);
    puts("phone search, download and restart passed");
}

void check_phone_search(kl_login **login,kl_core_eink *display,kl_core_font *font,const char *source) {
    library *ui=phone_library;
    int retry=getenv("KL_TEST_SEARCH_LOGIN")!=NULL;
    int renew=getenv("KL_TEST_DOWNLOAD_LOGIN")!=NULL;
    int detail=getenv("KL_TEST_DETAIL_LOGIN")!=NULL;
    int multi=getenv("KL_TEST_MULTI_LOGIN")!=NULL;
    int catalog=getenv("KL_TEST_CATALOG_LOGIN")!=NULL;
    assert(ui && !ui->login && *login);
    assert(catalog ? ui->catalog.visible : multi ? ui->view==RESULTS : detail ? ui->view==DETAIL : renew ? ui->downloads_open : retry ? search_login_action(ui) : ui->view==SOURCES);
    if (catalog || multi || detail || renew || getenv("KL_TEST_PHONE_DOWNLOAD")) {
        for (int i=0;i<1200 && access("phone-stopped",F_OK);++i) poll(NULL,0,50);
        assert(!access("phone-stopped",F_OK));
    }
    ui->login=*login;
    *login=NULL;
    if (catalog) {
        catalog_after_login(ui,display,font);
        phone_library=NULL;
        return;
    }
    if (multi) {
        geometry g=layout(display);
        finish_library_login(ui,KL_LOGIN_SUCCESS);
        assert(ui->pending==FIND && !ui->accounts.open);
        wait_library(ui);
        assert(ui->rows.count==2 && !ui->source[0] && !strcmp(ui->entry.text,"海岛"));
        assert(!strcmp(ui->rows.items[0].name,ui->rows.items[1].name) &&
               strcmp(ui->rows.items[0].source,source) && !strcmp(ui->rows.items[1].source,source));
        assert(ui->accounts.total==(getenv("KL_TEST_MULTI_MANY")?8:0));
        assert(!draw(ui,font,display,g,1));
        save_screen("input-results.pgm");
        assert(tap(ui,display,font,g,g.width/3,g.top+g.row+g.row/2));
        phone_detail_read(ui,display,font,source);
        phone_library=NULL;
        puts("multi login and online reading passed");
        return;
    }
    if (detail) {
        finish_library_login(ui,KL_LOGIN_SUCCESS);
        phone_detail_read(ui,display,font,source);
        phone_library=NULL;
        return;
    }
    if (renew) {
        finish_library_login(ui,KL_LOGIN_SUCCESS);
        assert(!ui->login && ui->downloads_open && ui->view==SHELF);
        kl_download_task *task=ui->downloads->tasks+1;
        assert(task->state==KL_DOWNLOAD_QUEUED && task->done==1 && !strcmp(task->title,"临海小记"));
        run_download(ui->downloads,task);
        assert(kl_download_saved(task) && task->done==2 && task->total==2);
        assert(kl_download_needs_login(ui->downloads->tasks));
        assert(!draw(ui,font,display,layout(display),1));
        save_screen("input-resumed.pgm");
        kl_download_close(ui->downloads);
        free_list(&ui->rows);
        phone_library=NULL;
        puts("download login and resume passed");
        return;
    }
    if (!retry) assert(!kl_core_text_input_init(&ui->entry,""));
    finish_library_login(ui,KL_LOGIN_SUCCESS);
    assert(!ui->login && ui->view==(retry?RESULTS:SEARCH) && !strcmp(ui->source,source));
    if (getenv("KL_TEST_SOURCE_PICKER")) pick_source_after_login(ui,display,font,source);
    assert(!draw(ui,font,display,layout(display),1));
    save_screen("input-search.pgm");
    if (getenv("KL_TEST_SEARCH_SCOPE")) {
        assert(!kl_core_text_input_init(&ui->entry,"不应保存"));
        open_tab(ui,NAV_SHELF);
        open_tab(ui,NAV_SEARCH);
        wait_library(ui);
        assert(!ui->scope_unavailable && !strcmp(ui->source,source) && !strcmp(ui->entry.text,"不应保存"));
        puts("source kept across tabs");
    } else if (getenv("KL_TEST_PHONE_DOWNLOAD")) phone_search_download(ui,display,font,source);
    phone_library=NULL;
}

static void check_restored_scope(library *ui,kl_core_eink *display,kl_core_font *font,
                                 const char *source,const char *mode) {
    geometry g=layout(display);
    assert(!kl_core_text_input_init(&ui->entry,""));
    tap_box(ui,display,font,g.nav.tabs[NAV_SEARCH]);
    assert(ui->view==SEARCH);
    if (!strcmp(mode,"all")) {
        assert(!ui->scope_unavailable && !*ui->source && !ui->selected_rules && ui->pending==IDLE);
        assert(!arrange_search(g,ui).reset.w);
        return;
    }
    assert(ui->scope_unavailable && !arrange_search(g,ui).test.w);
    if (strcmp(mode,"broken")) {
        assert(ui->pending==GET_SOURCES && !strcmp(ui->source,source));
        open_tab(ui,NAV_SEARCH);
        assert(!kl_core_text_input_init(&ui->entry,"测试"));
        search(ui);
        assert(ui->view==SEARCH && ui->pending==GET_SOURCES);
        assert(!kl_core_text_input_init(&ui->entry,""));
    }
    if (!strcmp(mode,"cancel")) {
        tap_box(ui,display,font,arrange_search(g,ui).reset);
        assert(!*ui->source && !ui->scope_unavailable && ui->pending==IDLE);
        return;
    }
    wait_library(ui);
    assert(ui->view==SEARCH && ui->keyboard && !ui->rows.count && !*ui->entry.text);
    assert(!draw(ui,font,display,g,1));
    if (!strcmp(mode,"ready")) {
        assert(!ui->scope_unavailable && !strcmp(ui->source,source) && *ui->source_name);
        assert(ui->selected_rules & SOURCE_LOGIN);
        save_screen("input-restored.pgm");
        phone_search_download(ui,display,font,source);
        return;
    }
    assert(ui->scope_unavailable && !ui->selected_rules && !arrange_search(g,ui).test.w && ui->notice);
    if (!strcmp(mode,"disabled")) {
        assert(strstr(ui->notice,"停用"));
        save_screen("input-disabled.pgm");
    } else if (!strcmp(mode,"missing")) assert(strstr(ui->notice,"找不到"));
    else assert(!strcmp(mode,"broken") && !*ui->source && strstr(ui->notice,"读取失败"));
    assert(!kl_core_text_input_init(&ui->entry,"不要发给其他书源"));
    search(ui);
    assert(ui->view==SEARCH && ui->pending==IDLE && ui->notice && strstr(ui->notice,"搜全部"));
    if (!strcmp(mode,"broken")) {
        tap_box(ui,display,font,arrange_search(g,ui).reset);
        assert(!*ui->source && !ui->scope_unavailable && !ui->notice);
    }
}

kl_login *login_from_library(kl_core_eink *display, kl_core_font *font, const char *program,
                             const char *state, const char *source, int signed_in) {
    static library ui;
    static kl_shelf_cache cache;
    static kl_selection selection;
    static kl_downloads queue;
    ui.shelf_cache = &cache;
    ui.selection = &selection;
    ui.downloads = &queue;
    ui.program = program;
    ui.state = state;
    ui.dav_field = -1;
    const char *restore=getenv("KL_TEST_RESTORE_SEARCH");
    if (restore) {
        check_restored_scope(&ui,display,font,source,restore);
        return NULL;
    }
    if (getenv("KL_TEST_CATALOG_LOGIN")) return login_from_catalog(&ui,display,font,source);
    if (getenv("KL_TEST_DOWNLOAD_LOGIN")) return login_from_download(&ui,display,font,source);
    if (getenv("KL_TEST_MULTI_LOGIN")) return login_from_results(&ui,display,font,source);
    if (getenv("KL_TEST_DETAIL_LOGIN")) return login_from_detail(&ui,display,font,source);
    show(&ui, SOURCES);
    while (ui.pending != IDLE) {
        poll(NULL, 0, 10);
        receipt(&ui);
    }
    geometry g = layout(display);
    if (getenv("KL_TEST_SOURCE_PICKER")) pick_source_before_login(&ui,display,font,source);
    assert((ui.rows.count >= 2 && ui.rows.count <= 4) && !draw(&ui,font,display,g,1));
    for (size_t i=0; i<ui.rows.count; ++i) {
        item *row = ui.rows.items+i;
        if (strcmp(row->source,source)) continue;
        const char *expected=signed_in ? "已登录" : row->source_rules & SOURCE_WEB_LOGIN ? "网页登录" : "登录";
        assert(row->account && !strcmp(source_login_label(row),expected));
        if (signed_in && getenv("KL_TEST_PERSONAL_SHELF")) {
            assert(row->source_rules & SOURCE_PERSONAL_SHELF);
            assert(!kl_core_text_input_init(&ui.entry,""));
            assert(tap(&ui,display,font,g,g.width/4,g.top+g.row*(1+i)+g.row/2));
            search_geometry s=arrange_search(g,&ui);
            assert(ui.view==SEARCH && s.personal.w && s.personal.h);
            assert(!draw(&ui,font,display,g,1));
            save_screen("shelf-entry.pgm");
            assert(tap(&ui,display,font,g,s.personal.x+s.personal.w/2,s.personal.y+s.personal.h/2));
            while (ui.pending!=IDLE) {
                poll(NULL,0,10);
                receipt(&ui);
            }
            assert(ui.view==RESULTS && ui.search_personal);
            if (getenv("KL_TEST_DEVICE_LOGIN")) {
                assert(personal_login_action(&ui) && !draw(&ui,font,display,g,1));
                save_screen("shelf-login.pgm");
                assert(tap(&ui,display,font,g,g.nav.next.x+g.nav.next.w/2,g.nav.next.y+g.nav.next.h/2));
                assert(ui.login);
                int action=login_from_shelf(ui.login);
                finish_library_login(&ui,action);
                assert(!ui.login && ui.pending==FIND && ui.search_requested==1);
                while (ui.pending!=IDLE) {
                    poll(NULL,0,10);
                    receipt(&ui);
                }
                puts("Rechecked shelf after website authorization");
            }
            int blocked=!strcmp(getenv("KL_TEST_PERSONAL_SHELF"),"blocked");
            if (blocked) {
                assert(!ui.rows.count && ui.notice && strstr(ui.notice,"转交登录凭据"));
            } else {
                assert(ui.rows.count==1 && !strcmp(ui.rows.items[0].name,"海岛来信"));
            }
            assert(!draw(&ui,font,display,g,1));
            free_list(&ui.rows);
            puts(blocked?"Blocked shelf on Kindle passed":"Authorized shelf on Kindle passed");
            return NULL;
        }
        if (getenv("KL_TEST_SEARCH_LOGIN")) {
            assert(!kl_core_text_input_init(&ui.entry,""));
            assert(tap(&ui,display,font,g,g.width/4,g.top+g.row*(1+i)+g.row/2));
            assert(ui.view==SEARCH && !strcmp(ui.source,source));
            submit_search(&ui,display,font);
            wait_library(&ui);
            if (getenv("KL_TEST_PAGE_LOGIN")) {
                assert(ui.rows.count==ROWS_PER_PAGE && ui.search_page==1 && !search_login_action(&ui));
                assert(tap(&ui,display,font,g,g.nav.next.x+g.nav.next.w/2,g.nav.next.y+g.nav.next.h/2));
                wait_library(&ui);
                assert(ui.rows.count==ROWS_PER_PAGE && ui.search_retry==2 && can_search_more(&ui));
                kl_core_ui_box first=search_login_button(&ui,g);
                assert(tap(&ui,display,font,g,first.x+first.w/2,first.y+first.h/2) && ui.login);
                finish_library_login(&ui,KL_LOGIN_CANCEL);
                assert(!ui.login && ui.pending==IDLE && ui.rows.count==ROWS_PER_PAGE && ui.search_retry==2);
            }
            assert(search_login_action(&ui) && !draw(&ui,font,display,g,1));
            save_screen("input-retry.pgm");
            kl_core_ui_box login=search_login_button(&ui,g);
            assert(tap(&ui,display,font,g,login.x+login.w/2,login.y+login.h/2));
            break;
        }
        tap(&ui,display,font,g,g.width*65/100,g.top+g.row*(1+i)+g.row/2);
    }
    kl_login *login = ui.login;
    ui.login = NULL;
    const char *challenge_mode=getenv("KL_TEST_INPUT_CHALLENGE");
    if (getenv("KL_TEST_PHONE_INPUT") && !getenv("KL_TEST_CANCEL_INPUT") &&
        !getenv("KL_TEST_INPUT_REJECT") && (!challenge_mode || !strcmp(challenge_mode,"ok"))) phone_library=&ui;
    else free_list(&ui.rows);
    assert(login);
    return login;
}
