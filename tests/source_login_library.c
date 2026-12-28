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

#define kl_worker_start library_start
#define kl_core_eink_present present_buffer
#include "library.c"
#undef kl_worker_start
#undef NDEBUG
#include <assert.h>

void save_screen(const char *name);
int login_from_shelf(kl_login *d);

void personal_shelf_layout(kl_core_eink *display,kl_core_font *font) {
    static library ui;
    static kl_shelf_cache cache;
    ui.program=no_network;
    ui.shelf_cache=&cache;
    ui.dav_field=-1;
    geometry g=layout(display);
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
        assert(!kl_core_text_keyboard_geometry(&ui.entry,g.width,g.height,&keys));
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
    puts("personal shelf layout and scoped search passed");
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
    show(&ui, SOURCES);
    while (ui.pending != IDLE) {
        poll(NULL, 0, 10);
        receipt(&ui);
    }
    geometry g = layout(display);
    assert((ui.rows.count >= 2 && ui.rows.count <= 4) && !draw(&ui,font,display,g,1));
    for (size_t i=0; i<ui.rows.count; ++i) {
        item *row = ui.rows.items+i;
        if (strcmp(row->source,source)) continue;
        const char *expected=signed_in ? "已登录" : row->source_rules & SOURCE_WEB_LOGIN ? "网页登录" : "登录";
        assert(row->login_label && !strcmp(row->login_label,expected));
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
                assert(tap(&ui,display,font,g,g.next.x+g.next.w/2,g.next.y+g.next.h/2));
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
        tap(&ui,display,font,g,g.width*65/100,g.top+g.row*(1+i)+g.row/2);
    }
    kl_login *login = ui.login;
    ui.login = NULL;
    free_list(&ui.rows);
    assert(login);
    return login;
}
