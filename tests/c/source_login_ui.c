/* KL_TEST_SOURCE_LOGIN=1 bash scripts/build-native.sh kindlepw2 (or kindlehf).
   Import sample() and spec() from source_login_replay.py into a fresh private
   state, optionally adding flow_spec() for argv[9].
   KL_TEST_LOGIN_STEPS runs only the synthetic multi-step form in argv[7].
   With argv[10], use phone_sample() and code_spec() from source_phone_replay.py.
   With KL_TEST_SITE_COOKIE=1, use site_sample() and the local TLS worker.
   With KL_TEST_PERSONAL_DEVICE=1, use personal_device_replay.py.
   Add KL_TEST_DEVICE_LOGIN=1 for the same site's HTTPS sign-in form.
   KL_TEST_DEVICE_WINDOW selects a single window in the multi-process storage test.
   Add KL_TEST_DEVICE_POINT=1 for the synthetic image-submit second step.
   Add KL_TEST_DEVICE_RANGE=1 for a volume slider on the second step.
   Add KL_TEST_DEVICE_OVERLAY=1 for a movable bookmark preview.
   Add KL_TEST_DEVICE_CANVAS=1 for a live bookmark preview.
   Add KL_TEST_DEVICE_CANVAS_NEXT=1 to confirm a second, independent preview.
   Add KL_TEST_DEVICE_ENGINE=1 to exercise the browser against a JS fixture.
   With KL_TEST_READING=1 run phone_reading_replay.py in private tmpfs.
   With KL_TEST_ASSIST=1 choose the computer instead of the local browser.
   KL_TEST_ASSIST_OFFLINE=1 tests no listener; KL_TEST_ASSIST_DROP=1 expects
   the peer to disconnect before it provides the first browser frame.
   KL_TEST_ENGINE_GENERIC=1 uses generic_site() as argv[7] and skips book tests.
   KL_TEST_ENGINE_SAMPLE=1 uses site_sample() and skips unrelated book tests.
   Inputs and submit are centred at x=300, KL_TEST_ENGINE_Y=180,260,340.
   Add KL_TEST_DEVICE_UNSUPPORTED=1 to test a script-only page instead
   (serve it as the initial HTML response without executing the script).
   Serve a one-chapter /json/toc linking /text and pass a picture
   of the test code to getVerificationCode. Simulate input and presentation. */
#define main login_reader_main
#define kl_power_wait scripted_input
#define kl_core_eink_present present_buffer
#define kl_core_eink_present_area present_area
#include "reader.c"
static int wifi_unavailable;
static int loopback_wifi(char *ip,char *mask) {
    if (wifi_unavailable) return -1;
    strcpy(ip,"127.0.0.1");
    strcpy(mask,"255.0.0.0");
    return 0;
}
#define portal_wifi loopback_wifi
#include "login/source_login.c"
#include "ui/clipboard.h"
#undef main
#undef NDEBUG
#include <assert.h>
#include <poll.h>

static reading app;
static kl_core_eink screen;
static kl_core_event up;
static int stage;
kl_login *login_from_library(kl_core_eink *, kl_core_font *, const char *, const char *, const char *, int);
void personal_shelf_layout(kl_core_eink *,kl_core_font *);
void wifi_library_ui(kl_core_eink *,kl_core_font *,const char *,const char *,const char *);
void resource_library_ui(kl_core_eink *,kl_core_font *,const char *,const char *,const char *);
void run_download(kl_downloads *,kl_download_task *);
void check_phone_search(kl_login **,kl_core_eink *,kl_core_font *,const char *);

int present_buffer(kl_core_eink *display,int intent,uint32_t footer) {
    return !kl_core_eink_draw_page(display);
}
int present_area(kl_core_eink *display,int intent,uint32_t top,uint32_t footer) {
    return present_buffer(display,intent,footer);
}
void save_screen(const char *name) {
    // A dozen full-screen PGM files per replay can exhaust a small guest's
    // tmpfs. Multi-site tests only need their selected interaction frames.
    const char *capture=getenv("KL_TEST_CAPTURE");
    if (capture && !strstr(capture,name)) return;
    FILE *out=fopen(name,"wb");
    assert(out);
    fprintf(out,"P5\n%u %u\n255\n",screen.xres,screen.yres);
    size_t n=(size_t)screen.xres*screen.yres;
    assert(fwrite(screen.render_buffer,1,n,out)==n);
    fclose(out);
}
static box submit_key(kl_login *d, const char *answer) {
    kl_core_text_keyboard_layout g;
    assert(!kl_core_text_keyboard_geometry_with_options(&d->entry,screen.xres,screen.yres,keyboard(d),&g));
    assert(kl_core_text_input_paste(&d->entry,answer)>0);
    return g.submit;
}
static int press(kl_core_event *event,box area) {
    assert(area.w && area.h);
    *event=(kl_core_event){.type=KL_CORE_EV_TOUCH_DOWN,.x=area.x+area.w/2,.y=area.y+area.h/2};
    up=*event;
    up.type=KL_CORE_EV_TOUCH_UP;
    ++stage;
    return 1;
}
int scripted_input(const kl_power *power,kl_core_input *input,kl_core_event *event,
                   int timeout,int dragging,int worker_fd) {
    if (up.type) { *event=up; up.type=0; return 1; }
    kl_login *d=app.login;
    if (d && d->edit==MAX_FIELDS) {
        assert(stage==3 && d->image && d->iw>8 && d->entry.mode==KL_CORE_TEXT_NUMBER);
        save_screen("code.pgm");
        return press(event,submit_key(d,"3569"));
    }
    if (app.worker.pid || (d && d->job.pid)) { poll(NULL,0,15); return 0; }
    if (stage==0) {
        assert(opening_failed(&app) && app.login_required);
        save_screen("expired.pgm");
        return press(event,arrange_failure(&app).retry);
    }
    if (stage==1) { assert(d && d->confirm); return press(event,d->submit); }
    if (stage==2) { assert(d && d->count==5); return press(event,d->fields[3].cell); }
    if (stage!=4 || !app.content) fprintf(stderr,"stage=%d %s\n",stage,d?d->notice:"closed");
    assert(stage==4 && app.content && strstr(app.content,"welcome") && app.current==0);
    save_screen("resumed.pgm");
    *event=(kl_core_event){.type=KL_CORE_EV_KEY,.code=KEY_BACK,.value=1};
    ++stage;
    return 1;
}

static int run_action(kl_login *d,box cell) {
    assert(cell.w && cell.h);
    int w=screen.xres,h=screen.yres;
    kl_core_event e={.type=KL_CORE_EV_TOUCH_DOWN,.x=cell.x+cell.w/2,.y=cell.y+cell.h/2};
    assert(!kl_login_event(d,w,h,&e));
    e.type=KL_CORE_EV_TOUCH_UP;
    int result=kl_login_event(d,w,h,&e);
    while (!result && d->job.pid && !waiting_form(d) && !d->phone && !d->web &&
           !d->browser.poll_at && d->edit!=MAX_FIELDS) {
        poll(NULL,0,10);
        result=kl_login_event(d,w,h,NULL);
    }
    if (!result) assert(!kl_login_paint(d,&screen,app.reader.chrome));
    return result;
}

/* Use a synthetic prompt to exercise isolated UI transitions without
   another network request, login attempt or child process. */
static int web_prompt(kl_login *d,const char *json) {
    d->expected=strlen(json);
    d->bytes=(unsigned char *)strdup(json);
    assert(d->bytes);
    int result=receive_web(d);
    clear_frame(d);
    return result;
}

/* Return a single solid frame in two parts. Only the current callback
   should change pixels, and only once its last byte has been received. */
static void canvas_reply(kl_login *d,int peer,const char *command,int gray,int expected) {
    unsigned char reply[8+16*6], packet[64];
    uint32_t length=htonl(0xc0000000u|(sizeof(reply)-4));
    memcpy(reply,&length,4);
    memcpy(reply+4,"KLC4",4);
    memset(reply+8,gray,sizeof(reply)-8);
    int w=screen.xres, h=screen.yres, previous=d->web->pixels[0];
    assert(!kl_login_event(d,w,h,NULL));
    int n=recv(peer,packet,sizeof(packet),MSG_DONTWAIT);
    assert(n==4+(int)strlen(command) && web_u32(packet)==n-4 && !memcmp(packet+4,command,n-4));
    assert(send(peer,reply,10,0)==10);
    assert(!kl_login_event(d,w,h,NULL) && d->web->pixels[0]==previous);
    assert(send(peer,reply+10,sizeof(reply)-10,0)==sizeof(reply)-10);
    assert(!kl_login_event(d,w,h,NULL) && d->web->pixels[0]==expected);
}

/* A socket pair lets us delay each frame deterministically, even on a fast
   host. No tap during the exchange may submit a form. */
static void canvas_boundaries(void) {
    kl_login d={.host="login.example.invalid:443",.submitted_phone=PHONE_DEVICE,.edit=-1};
    const char prompt[]="{\"host\":\"login.example.invalid:443\",\"title\":\"音量\",\"items\":["
        "{\"name\":\"音量\",\"type\":\"range\",\"min\":0,\"max\":100,\"step\":5,\"value\":50},"
        "{\"name\":\"确认\",\"type\":\"submit\"}]}";
    uint32_t length=htonl(sizeof(prompt)-1);
    d.expected=12+sizeof(prompt)-1+16*6;
    d.bytes=calloc(1,d.expected);
    assert(d.bytes);
    memcpy(d.bytes,"KLC3",4);
    memcpy(d.bytes+4,&length,4);
    memcpy(d.bytes+12,prompt,sizeof(prompt)-1);
    d.bytes[11]=6;
    assert(receive_web(&d)<0 && !d.web); /* zero width */
    d.bytes[9]=16;
    d.bytes[10]=1;
    assert(receive_web(&d)<0 && !d.web); /* too tall */
    d.bytes[10]=0;
    --d.expected;
    assert(receive_web(&d)<0 && !d.web); /* missing pixel */
    ++d.expected;
    assert(receive_web(&d)>0 && d.web && d.web->canvas.active);
    clear_frame(&d);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    box submit=d.web->items[1].cell, image=d.web->image;
    int pair[2], w=screen.xres, h=screen.yres;
    assert(!socketpair(AF_UNIX,SOCK_STREAM,0,pair));
    d.job.interactive=d.job.pid=1;
    d.job.sidecar=fdopen(pair[0],"r+");
    assert(d.job.sidecar);
    kl_core_event e={.type=KL_CORE_EV_TOUCH_DOWN,.x=image.x+image.w/2,.y=image.y+image.h/2};
    assert(!kl_login_event(&d,w,h,&e));
    e.type=KL_CORE_EV_TOUCH_MOVE;
    for (int i=1;i<=3;++i) {
        e.x=image.x+i*image.w/4;
        assert(!kl_login_event(&d,w,h,&e));
    }
    e.type=KL_CORE_EV_TOUCH_UP;
    assert(!kl_login_event(&d,w,h,&e));
    assert(!run_action(&d,submit) && d.web && d.web->canvas.reply_until);
    canvas_reply(&d,pair[1],"pointerdown 50",1,0);
    canvas_reply(&d,pair[1],"pointermove 75",2,0);
    canvas_reply(&d,pair[1],"pointerup 75",3,3);
    assert(!d.web->canvas.reply_until && d.web->canvas.dirty);
    assert(!run_action(&d,submit) && d.web && !d.bytes && !d.web->canvas.dirty);
    const char *value=d.web->items->value;
    range_layout g=range_geometry(d.web->items->cell);
    int center=(image.y+image.h/2)*w+image.x+image.w/2;
    assert(screen.render_buffer[center]==3 && !strcmp(value,"75"));

    /* Cancellation discards queued movement. Neither an old reply nor
       a new tap on the stepper may undo the restoration. */
    e.type=KL_CORE_EV_TOUCH_DOWN;
    e.x=image.x+image.w/4;
    assert(!kl_login_event(&d,w,h,&e));
    e.type=KL_CORE_EV_TOUCH_MOVE;
    e.x=image.x+image.w/2;
    assert(!kl_login_event(&d,w,h,&e) && !strcmp(value,"50"));
    e.type=KL_CORE_EV_TOUCH_CANCEL;
    assert(!kl_login_event(&d,w,h,&e) && !strcmp(value,"75"));
    assert(!run_action(&d,g.plus) && !strcmp(value,"75") && kl_login_wait(&d)>0);
    canvas_reply(&d,pair[1],"pointerdown 25",4,3);
    canvas_reply(&d,pair[1],"pointercancel 75",5,5);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome) && screen.render_buffer[center]==5);

    /* A reply received before cancellation but awaiting its e-ink
       refresh must not be painted after cancellation either. */
    e.type=KL_CORE_EV_TOUCH_DOWN;
    assert(!kl_login_event(&d,w,h,&e));
    canvas_reply(&d,pair[1],"pointerdown 50",6,6);
    e.type=KL_CORE_EV_TOUCH_CANCEL;
    assert(!kl_login_event(&d,w,h,&e) && !strcmp(value,"75"));
    assert(!kl_login_paint(&d,&screen,app.reader.chrome) && screen.render_buffer[center]==5);
    canvas_reply(&d,pair[1],"pointercancel 75",7,7);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome) && screen.render_buffer[center]==7);

    /* Rapid +/- presses accumulate on the local value. A drag or submit
       remains blocked until the last acknowledgement has been painted. */
    for (int i=0;i<3;++i) assert(!run_action(&d,g.plus) && atoi(value)==80+i*5);
    assert(!run_action(&d,g.minus) && !strcmp(value,"85"));
    assert(!run_action(&d,image) && !d.web->drag && !strcmp(value,"85"));
    assert(!run_action(&d,submit) && d.web && d.web->canvas.reply_until);
    canvas_reply(&d,pair[1],"input 80",8,7);
    canvas_reply(&d,pair[1],"input 85",9,9);
    assert(!run_action(&d,submit) && d.web && !d.bytes && screen.render_buffer[center]==9);
    assert(!d.web->canvas.adjusting && !d.web->canvas.dirty);

    /* A second finger cannot take ownership of the first tap. */
    e=(kl_core_event){.type=KL_CORE_EV_TOUCH_DOWN,.x=g.plus.x+g.plus.w/2,.y=g.plus.y+g.plus.h/2};
    assert(!kl_login_event(&d,w,h,&e));
    e.x=submit.x+submit.w/2;
    e.y=submit.y+submit.h/2;
    assert(!kl_login_event(&d,w,h,&e));
    e.type=KL_CORE_EV_TOUCH_UP;
    assert(!kl_login_event(&d,w,h,&e) && d.web && !d.bytes && !strcmp(value,"85"));

    e.type=KL_CORE_EV_TOUCH_DOWN;
    e.x=image.x+image.w/2;
    e.y=image.y+image.h/2;
    assert(!kl_login_event(&d,w,h,&e));
    unsigned char reply[8+16*6]={0};
    length=htonl(0xc0000000u|(sizeof(reply)-4));
    memcpy(reply,&length,4);
    memcpy(reply+4,"KLC3",4); /* Only KLC4 can update an existing canvas. */
    assert(send(pair[1],reply,sizeof(reply),0)==sizeof(reply));
    assert(kl_login_event(&d,w,h,NULL)==KL_LOGIN_CANCEL && !d.bytes);
    fclose(d.job.sidecar);
    close(pair[1]);
    clear_web(&d);
    puts("live preview frame bounds, fragmented replies, gesture merging and separate confirmation passed");
}
static void web_boundaries(void) {
    kl_login d={.host="login.example.invalid:443",.submitted_phone=PHONE_DEVICE,.edit=-1};
    const char *prompt="{\"host\":\"login.example.invalid:443\",\"title\":\"验证身份\",\"items\":["
                       "{\"name\":\"手机号\",\"type\":\"tel\"},{\"name\":\"下一步\",\"type\":\"link\"}]}";
    assert(web_prompt(&d,"{\"host\":\"login.example.invalid\",\"title\":\"验证身份\",\"items\":["
                         "{\"name\":\"下一步\",\"type\":\"link\"}]}")<0 && !d.web);
    assert(web_prompt(&d,"{\"host\":\"login.example.invalid:443\",\"title\":\"验证身份\",\"items\":["
                         "{\"name\":\"后端\",\"type\":\"hidden\"},{\"name\":\"登录\",\"type\":\"submit\"}]}")<0 && !d.web);
    assert(web_prompt(&d,"{\"host\":\"login.example.invalid:443\",\"title\":\"验证身份\",\"items\":["
                         "{\"name\":\"确认选择\",\"type\":\"image\"}]}")<0 && !d.web);
    const char *ranges[]={
        "\"min\":1,\"max\":6,\"step\":0,\"value\":1",
        "\"min\":1,\"max\":6,\"step\":2,\"value\":4",
        "\"min\":1,\"max\":6,\"step\":1,\"value\":7",
        "\"min\":-2147483648,\"max\":6,\"step\":1,\"value\":1",
        "\"min\":1,\"max\":6,\"step\":0.5,\"value\":1",
        "\"min\":-3,\"max\":4,\"step\":2,\"value\":-1"
    };
    for (size_t i=0;i<sizeof(ranges)/sizeof(*ranges);++i) {
        char json[320];
        snprintf(json,sizeof(json),"{\"host\":\"login.example.invalid:443\",\"title\":\"音量\",\"items\":["
                                   "{\"name\":\"音量\",\"type\":\"range\",%s},{\"name\":\"确认\",\"type\":\"submit\"}]}",
                 ranges[i]);
        if (i+1<sizeof(ranges)/sizeof(*ranges)) assert(web_prompt(&d,json)<0 && !d.web);
        else assert(web_prompt(&d,json)>0 && d.web);
    }
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    range_layout layout=range_geometry(d.web->items->cell);
    assert(!run_action(&d,layout.minus) && !strcmp(d.web->items->value,"-3"));
    assert(!run_action(&d,layout.minus) && !strcmp(d.web->items->value,"-3"));
    assert(!run_action(&d,(box){layout.rail.x+layout.rail.w-1,layout.rail.y,1,1}));
    assert(!run_action(&d,layout.plus) && !strcmp(d.web->items->value,"3"));
    assert(!d.bytes && d.edit<0);
    /* Verify blending and repaint with solid synthetic gray samples only. */
    unsigned char background[]={255,255,255,255,255,255};
    unsigned char strip[]={0,0,0,128,0,255};
    unsigned char raster[3*8]={0};
    painter canvas={raster,8,3,8,NULL};
    d.web->pixels=background;
    d.web->overlay=strip;
    d.web->iw=6;
    d.web->ih=1;
    d.web->ow=3;
    assert(!paint_web_image(d.web,&canvas,(box){1,1,6,1}));
    assert(!memcmp(raster+9,(unsigned char[]){255,255,255,255,127,0},6));
    adjust_range(&d,0,-3);
    assert(!paint_web_image(d.web,&canvas,(box){1,1,6,1}));
    assert(!memcmp(raster+9,(unsigned char[]){255,127,0,255,255,255},6));
    d.web->pixels=d.web->overlay=NULL;
    clear_web(&d);
    /* An incomplete or unsupported image must not expose a usable form. */
    size_t n=strlen(prompt);
    d.expected=8+n+12;
    d.bytes=calloc(1,d.expected);
    assert(d.bytes);
    memcpy(d.bytes,"KLC1",4);
    memcpy(d.bytes+8,prompt,n);
    uint32_t bytes=htonl(n);
    memcpy(d.bytes+4,&bytes,4);
    assert(receive_web(&d)<0 && !d.web);
    d.expected-=12;
    assert(receive_web(&d)<0 && !d.web);
    memset(d.bytes+4,255,4);
    assert(receive_web(&d)<0 && !d.web);
    clear_frame(&d);
    /* A second image must not turn an arbitrary form into a preview. */
    d.expected=12+n+2;
    d.bytes=calloc(1,d.expected);
    assert(d.bytes);
    memcpy(d.bytes,"KLC2",4);
    memcpy(d.bytes+4,&bytes,4);
    memcpy(d.bytes+12,prompt,n);
    uint32_t length=htonl(1);
    memcpy(d.bytes+8,&length,4);
    assert(receive_web(&d)<0 && !d.web);
    --d.expected;
    assert(receive_web(&d)<0 && !d.web);
    memset(d.bytes+8,255,4);
    assert(receive_web(&d)<0 && !d.web);
    memcpy(d.bytes,"KLC3",4);
    memcpy(d.bytes+8,(unsigned char[]){0,1,0,1},4);
    assert(receive_web(&d)<0 && !d.web); /* canvas requires range + submit */
    clear_frame(&d);
    assert(web_prompt(&d,prompt)>0 && d.web);
    strcpy(d.web->items[0].value,"123456");
    assert(!submit_web(&d,1) && !d.web && d.frame==SUBMISSION);
    const char *empty="{\"index\":1,\"values\":[\"\",\"\"]}";
    uint32_t size;
    memcpy(&size,d.bytes,4);
    assert(ntohl(size)==strlen(empty) && d.expected==4+strlen(empty) && !memcmp(d.bytes+4,empty,strlen(empty)));
    clear_frame(&d);
    assert(web_prompt(&d,prompt)>0 && !d.web->items[0].value[0]);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(!run_action(&d,d.web->items[0].cell) && d.entry.mode==KL_CORE_TEXT_NUMBER);
    assert(kl_core_text_input_set(&d.entry,"123456")>0);
    d.reader=&d.job; /* Enable the timeout guard without launching a worker. */
    d.deadline=seconds();
    assert(kl_login_event(&d,screen.xres,screen.yres,NULL)==KL_LOGIN_CANCEL && !d.web && !*d.entry.text);
    puts("website authority, hidden fields, link isolation, second prompt and timeout passed");
}

static box page_point(const kl_login *d,int x,int y) {
    box v=d->browser.viewport;
    assert(v.w>0 && v.h>0 && v.w*6==v.h*5);
    assert(x>=0 && x<WEB_WIDTH && y>=0 && y<WEB_HEIGHT);
    return (box){v.x+(2*x+1)*v.w/(2*WEB_WIDTH),v.y+(2*y+1)*v.h/(2*WEB_HEIGHT),1,1};
}

static int snapshot(kl_login *d,int w,int h,size_t size) {
    d->expected=size;
    d->bytes=malloc(size);
    assert(d->bytes && size>=8);
    memcpy(d->bytes,"KLB1",4);
    d->bytes[4]=w>>8; d->bytes[5]=w;
    d->bytes[6]=h>>8; d->bytes[7]=h;
    memset(d->bytes+8,123,size-8);
    int result=receive_web(d);
    clear_frame(d);
    return result;
}

static void expect_command(kl_login *d,const char *command) {
    uint32_t length;
    assert(d->frame==SUBMISSION && d->bytes && !d->browser.poll_at);
    memcpy(&length,d->bytes,4);
    assert(ntohl(length)==strlen(command) && d->expected==4+strlen(command));
    assert(!memcmp(d->bytes+4,command,strlen(command)));
    clear_frame(d);
}

// No network or child process. Also exercise narrow portrait, wide landscape
// and a long authority split over several lines in the browser header.
static void assist_layout(void) {
    kl_login d={.edit=-1};
    const char opened[]="{\"result\":{\"outcome\":\"opened\",\"status\":\"signedIn\"}}";
    const char grant[]="{\"result\":{\"outcome\":\"authorized\",\"status\":\"signedIn\"}}";
    const char success[]="{\"result\":{\"outcome\":\"success\",\"status\":\"signedIn\"}}";
    d.phone_form=INPUT_SUBMITTED;
    assert(reply(&d,opened,strlen(opened))==KL_LOGIN_WAIT && !kl_login_completed(&d,KL_LOGIN_CANCEL));
    assert(!kl_login_phone_source(&d));
    assert(reply(&d,success,strlen(success))==KL_LOGIN_SUCCESS && !kl_login_phone_source(&d));
    d.phone_form=INPUT_SUBMITTED;
    assert(reply(&d,grant,strlen(grant))==KL_LOGIN_WAIT && kl_login_completed(&d,KL_LOGIN_CANCEL));
    assert(kl_login_phone_source(&d));
    kl_login code={.edit=MAX_FIELDS,.phone_form=INPUT_SUBMITTED,.redraw=1};
    strcpy(code.title,"📖 灯塔书库 · 验证长书源名称在不同尺寸下不影响返回和键盘");
    assert(!kl_core_text_input_init_with_limit(&code.entry,"",96));
    kl_core_text_input_set_mode(&code.entry,KL_CORE_TEXT_NUMBER);
    assert(!kl_login_paint(&code,&screen,app.reader.chrome));
    assert(code.back.w>0 && code.back.h>0 && code.back.x+code.back.w<screen.xres/2);
    assert(!kl_login_completed(&d,KL_LOGIN_LOGOUT) && !kl_login_completed(&d,KL_LOGIN_SHELF));
    d.unverified=1;
    assert(!kl_login_completed(&d,KL_LOGIN_CANCEL));
    d=(kl_login){.edit=-1};
    d.job.pid=1; // display the interactive choices only
    int w=screen.xres,h=screen.yres;
    const char *host="wwwwwwwwwwwwwwwwwwwwwwwwwwwwwwww.example.invalid";
    char payload[1200];
    int n=snprintf(payload,sizeof(payload),
                   "{\"mode\":\"web\",\"deviceGrant\":true,\"host\":\"%s\",\"url\":\"https://%s/%0950d\"}",host,host,1);
    assert(n>0 && (size_t)n<sizeof(payload));
    d.bytes=(unsigned char *)payload;
    d.expected=n;
    assert(receive_phone(&d)==1 && d.device_grant);
    d.bytes=NULL;
    d.expected=0;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(d.authorize.w && d.submit.w && d.submit.y+d.submit.h<=h && d.authorize.y+d.authorize.h<=d.back.h);
    assert(!d.device.w && !d.assist.w && !d.cookie.w && !d.companion.w);
    n=snprintf(payload,sizeof(payload),
                   "{\"mode\":\"web\",\"host\":\"%s\",\"url\":\"https://%s/%0950d\"}",host,host,1);
    assert(n>0 && (size_t)n<sizeof(payload));
    d.bytes=(unsigned char *)payload;
    d.expected=n;
    assert(receive_phone(&d)==1 && !d.device_grant);
    d.bytes=NULL;
    d.expected=0;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(d.device.x+d.device.w<d.assist.x && d.assist.x+d.assist.w<=w);
    assert(d.assist.y+d.assist.h<d.cookie.y && d.cookie.y+d.cookie.h<=h);
    assert(d.authorize.w && d.authorize.y+d.authorize.h<=d.back.h);
    d.portal.active=1;
    const char *ready="{\"address\":\"http://192.168.100.222:65535\",\"code\":\"12345678\"}";
    strcpy(d.portal.ip,"192.168.100.222");
    d.portal.job.reply=strdup(ready);
    assert(portal_ready(&d.portal,strlen(ready)));
    d.redraw=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(!back(&d) && !d.portal.active);
    assert(d.companion.w && d.assist.x+d.assist.w<d.companion.x &&
           d.companion.x+d.companion.w<=w && d.companion.y+d.companion.h<d.cookie.y);
    d.portal.active=d.portal.reading=1;
    d.redraw=1;
    strcpy(d.portal.address,"http://192.168.100.222:65535");
    uint8_t work[qrcodegen_BUFFER_LEN_MAX];
    assert(qrcodegen_encodeText("http://192.168.100.222:65535/#read1.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                               work,d.portal.qr,qrcodegen_Ecc_MEDIUM,1,40,qrcodegen_Mask_AUTO,true));
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    d.redraw=d.portal.connected=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(!offers_shelf(&d));
    strcpy(d.host,"fanqienovel.com");
    memset(d.approved_revision,'a',64);
    assert(offers_shelf(&d));
    d.redraw=d.portal.reviewing=1;
    d.portal.connected=0;
    const char *book="{\"title\":\"海岛来信 · 书名很长的第一个版本\",\"bookId\":\"1234567890\",\"chapterId\":\"123\"}";
    for (int i=0;i<8;++i) assert(!selected_book(book,strlen(book),&d.portal));
    assert(!strcmp(d.portal.suffixes[0],"67890"));
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(d.approve.w && d.approve.y+d.approve.h<=h && d.portal.limit>=1);
    if (d.portal.limit<8) {
        box more=d.portal.more;
        assert(more.w && more.x+more.w<d.approve.x);
        assert(!tap(&d,w,h,more.x+1,more.y+1));
        assert(d.portal.first==d.portal.limit && !kl_login_paint(&d,&screen,app.reader.chrome));
    }
    d.redraw=d.portal.importing=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome) && !d.approve.w && !d.portal.more.w);
    d.portal.importing=0;
    d.portal.completed=8;
    d.redraw=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome) && d.approve.y+d.approve.h<=h);
    assert(tap(&d,w,h,d.approve.x+1,d.approve.y+1)==KL_LOGIN_SHELF);
    d.portal.reviewing=0;
    d.portal.connected=1;
    strcpy(d.host,host);
    d.portal.chapter.body=calloc(PHONE_CHAPTER_BYTES+1,1);
    assert(d.portal.chapter.body);
    strcpy(d.portal.chapter.title,"手机伴读");
    for (int n=0;n<300;++n) strcat(d.portal.chapter.body,"跨屏幕测试 • 正文第一行。\n");
    d.redraw=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(d.portal.chapter.layout.page_count>1 && d.portal.chapter.width<w && d.portal.chapter.height<h);
    assert(phone_chapter_turn(&d.portal.chapter,1));
    close_portal(&d);
    d.portal.active=d.portal.input=1;
    d.redraw=1;
    strcpy(d.portal.address,"http://192.168.100.222:65535");
    strcpy(d.title,"海岛书库");
    strcpy(d.revision,"abcd1234");
    assert(qrcodegen_encodeText("http://192.168.100.222:65535/#input1.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                               work,d.portal.qr,qrcodegen_Ecc_MEDIUM,1,40,qrcodegen_Mask_AUTO,true));
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    d.portal.connected=d.portal.review=d.redraw=1;
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(d.approve.w>0 && d.approve.y>d.back.h && d.approve.y+2*d.approve.h<=h);
    close_portal(&d);
    for (int state=ASSIST_OFFLINE;state<=ASSIST_CONFIRM;++state) {
        d.assist_state=state;
        d.redraw=1;
        assert(!kl_login_paint(&d,&screen,app.reader.chrome));
        assert(d.assist_action.y>d.back.h && d.assist_action.y+d.assist_action.h<=h);
    }
    d.job.pid=0;
    d.phone=PHONE_NONE;
    d.submitted_phone=PHONE_DEVICE;
    d.assist_state=ASSIST_ACTIVE;
    assert(snapshot(&d,600,720,WEB_SNAPSHOT)==1 && !kl_login_paint(&d,&screen,app.reader.chrome));
    box view=d.browser.viewport;
    assert(view.y>=d.back.h && view.y+view.h<=d.browser.buttons[0].y);
    assert(view.w*6==view.h*5 && view.w>0 && d.browser.buttons[3].x+d.browser.buttons[3].w<=w);
    clear_web(&d);
    printf("assistant layout %dx%d passed\n",w,h);
}

static void browser_boundaries(void) {
    kl_login d={.host="login.example.invalid:443",.submitted_phone=PHONE_DEVICE,.edit=-1};
    assert(snapshot(&d,0,0,8)<0 && snapshot(&d,600,720,8)<0);
    assert(snapshot(&d,601,720,WEB_SNAPSHOT)<0 && !d.browser.snapshot);
    assert(snapshot(&d,600,720,WEB_SNAPSHOT)==1 && d.redraw);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(!d.redraw && kl_login_wait(&d)>0);
    assert(!run_action(&d,d.browser.buttons[3]) && !d.bytes && d.browser.poll_at);
    assert(!run_action(&d,d.browser.buttons[2]) && d.edit<0);
    box point=page_point(&d,300,260);
    assert(screen.render_buffer[point.y*screen.xres+point.x]==123);
    assert(!run_action(&d,point));
    int x,y;
    assert(d.bytes && d.expected<32);
    char cmd[32]={0};
    memcpy(cmd,d.bytes+4,d.expected-4);
    assert(sscanf(cmd,"tap %d %d",&x,&y)==2 && abs(x-300)<=1 && abs(y-260)<=1);
    expect_command(&d,cmd);
    assert(snapshot(&d,0,0,8)==1 && !d.redraw);
    assert(!run_action(&d,d.browser.buttons[0]));
    expect_command(&d,"scroll -320");
    assert(snapshot(&d,600,720,WEB_SNAPSHOT)==1 && !d.redraw);
    assert(!run_action(&d,d.browser.buttons[1]));
    expect_command(&d,"scroll 320");
    assert(snapshot(&d,0,0,8)==1);
    assert(!run_action(&d,d.browser.buttons[2]));
    assert(kl_core_text_input_set(&d.entry,"discard")>0);
    assert(!run_action(&d,d.back) && !*d.entry.text && d.browser.snapshot);
    assert(!run_action(&d,d.browser.buttons[2]));
    assert(!run_action(&d,submit_key(&d,"one two")) && !*d.entry.text);
    expect_command(&d,"text one two");
    assert(snapshot(&d,0,0,8)==1 && !d.redraw);
    d.reader=&d.job;
    d.browser.poll_at=login_ms();
    assert(!kl_login_event(&d,screen.xres,screen.yres,NULL));
    assert(d.browser.polling && !tap_browser(&d,point.x,point.y) && d.browser.deferred);
    expect_command(&d,"poll");
    assert(snapshot(&d,0,0,8)==1 && !d.redraw && d.browser.deferred && !d.browser.polling);
    d.browser.poll_at=0;
    memset(d.browser.snapshot+8,255,WEB_WIDTH*WEB_HEIGHT);
    assert(snapshot(&d,600,720,WEB_SNAPSHOT)==1 && !d.browser.deferred);
    d.deadline=seconds();
    assert(kl_login_event(&d,screen.xres,screen.yres,NULL)==KL_LOGIN_CANCEL && !d.browser.snapshot);
    d.reader=NULL;
    assert(snapshot(&d,600,720,WEB_SNAPSHOT)==1);
    assert(!kl_login_paint(&d,&screen,app.reader.chrome));
    assert(run_action(&d,d.back)==KL_LOGIN_CANCEL);
    clear_web(&d);
    puts("browser frame sizes, scaled tap, scroll, private input, heartbeat and cancellation passed");
}

static void engine_poll(kl_login *d) {
    poll(NULL,0,1500);
    assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    while (d->job.pid && !d->browser.poll_at) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->browser.poll_at && !kl_login_paint(d,&screen,app.reader.chrome));
}

static void engine_login(kl_login *d) {
    assert(d->browser.snapshot && !d->web && !d->phone && !*d->qr && *d->host);
    int y[]={180,260,340};
    const char *custom=getenv("KL_TEST_ENGINE_Y");
    if (custom) assert(sscanf(custom,"%d,%d,%d",&y[0],&y[1],&y[2])==3);
    engine_poll(d);
    save_screen("engine-web.pgm");
    if (getenv("KL_TEST_ASSIST_EARLY")) {
        assert(!run_action(d,page_point(d,300,y[0])) && d->browser.poll_at);
        assert(!run_action(d,d->browser.buttons[3]) && !d->browser.snapshot);
        return;
    }
    for (int i=0;i<2;++i) {
        assert(!run_action(d,page_point(d,300,y[i])) && d->browser.poll_at);
        assert(!run_action(d,d->browser.buttons[2]) && d->edit==MAX_FIELDS);
        assert(keyboard(d)&KL_CORE_TEXT_KEYBOARD_PASSWORD);
        kl_core_text_keyboard_layout g;
        assert(!kl_core_text_keyboard_geometry_with_options(&d->entry,screen.xres,screen.yres,keyboard(d),&g));
        assert(!g.paste.w && !g.modes[KL_CORE_TEXT_PINYIN].w);
        box key=submit_key(d,i?"local-secret":"test@example.invalid");
        d->redraw=1;
        assert(!kl_login_paint(d,&screen,app.reader.chrome));
        if (i) save_screen("engine-keyboard.pgm");
        assert(!run_action(d,key) && !*d->entry.text && d->edit<0 && d->browser.poll_at);
    }
    assert(!run_action(d,page_point(d,300,y[2])) && d->browser.poll_at);
    engine_poll(d);
    // A click acknowledgement can still contain the old page. Wait for
    // the black header of the fixture's welcome page, never submit twice.
    for (int i=0;!custom && i<8 && d->browser.snapshot[8+215*WEB_WIDTH+104]>64;++i)
        engine_poll(d);
    save_screen("engine-result.pgm");
    if (!custom) assert(d->browser.snapshot[8+215*WEB_WIDTH+104]<=64);
    assert(!run_action(d,d->browser.buttons[3]) && !d->browser.snapshot);
    puts("browser text, click, poll and confirmation passed");
}

static void check_web_image(const web_form *web,int limit) {
    box b=web->image;
    assert(web->pixels && b.x>=0 && b.y>0 && b.w>0 && b.h>0);
    assert(b.x+b.w<=(int)screen.xres && b.y+b.h<=limit && limit<=(int)screen.yres);
    int ink=0,paper=0;
    for (int y=0;y<b.h;++y) for (int x=0;x<b.w;++x) {
        unsigned char shade=screen.render_buffer[(b.y+y)*screen.line_length+b.x+x];
        ink+=shade<64;
        paper+=shade>192;
    }
    assert(ink && paper);
}

/* Fixed fixture taps only. The test does not inspect the challenge content. */
static void select_web_point(kl_login *d) {
    web_form *web=d->web;
    assert(web && web->count==1 && is(web->items,"image") && web->pixels);
    box b=web->image, submit=web->items[0].cell;
    assert(b.x>0 && b.y>0 && b.w>0 && b.h>0 && b.y+b.h<submit.y);
    assert(b.x+b.w<=(int)screen.xres && submit.y+submit.h<=(int)screen.yres);
    save_screen("web-second-step.pgm");
    assert(!run_action(d,(box){b.x-1,b.y+b.h/2,1,1}) && d->web==web && !web->selected);
    assert(!run_action(d,submit) && d->web==web && !web->selected && !d->bytes);
    for (int part=1;part<=3;part+=2) {
        assert(!run_action(d,(box){b.x+part*b.w/4,b.y+b.h/2,1,1}));
        assert(d->web==web && web->selected && !d->bytes && d->edit<0);
        assert(abs(web->px-part*web->iw/4)<=1 && abs(web->py-web->ih/2)<=1);
    }
    save_screen("web-point-selected.pgm");
    assert(!run_action(d,submit));
}

static void canvas_ready(kl_login *d) {
    int64_t until=login_ms()+6000;
    while (d->web && (d->web->canvas.reply_until || d->redraw)) {
        assert(login_ms()<until);
        int wait=kl_login_wait(d);
        if (wait>0) poll(NULL,0,wait);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
        assert(!kl_login_paint(d,&screen,app.reader.chrome));
    }
    assert(d->web && !d->web->canvas.dirty && !d->bytes && kl_login_wait(d)>=1000);
}

/* The synthetic bookmark changes shade while held. A release over the
   submit button must still wait for a separate, deliberate tap. */
static void adjust_web_canvas(kl_login *d) {
    web_form *web=d->web;
    assert(web && web->canvas.active && web->count==2 && web->iw==220 && web->ih==72);
    assert(is(web->items,"range") && is(web->items+1,"submit"));
    const char *value=web->items->value;
    range_layout g=range_geometry(web->items->cell);
    box submit=web->items[1].cell, image=web->image;
    assert(image.w>40 && image.y+image.h<g.rail.y && g.span>40);
    assert(g.rail.y+g.rail.h<submit.y && submit.y+submit.h<=(int)screen.yres);
    unsigned char initial[220*72];
    memcpy(initial,web->pixels,sizeof(initial));
    assert(!strcmp(value,"50") && initial[16*220+110]==85);
    save_screen("web-canvas.pgm");
    assert(!run_action(d,g.minus) && !strcmp(value,"45"));
    canvas_ready(d);
    assert(memcmp(initial,web->pixels,sizeof(initial)));
    assert(!run_action(d,g.plus) && !strcmp(value,"50"));
    canvas_ready(d);
    assert(!memcmp(initial,web->pixels,sizeof(initial)));

    int w=screen.xres,h=screen.yres;
    kl_core_event e={.type=KL_CORE_EV_TOUCH_DOWN,.x=g.left+g.span/4,.y=g.rail.y+g.rail.h/2};
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"25"));
    e.type=KL_CORE_EV_TOUCH_CANCEL;
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"50") && !web->drag);
    canvas_ready(d);
    assert(!memcmp(initial,web->pixels,sizeof(initial)));

    e=(kl_core_event){.type=KL_CORE_EV_TOUCH_DOWN,.x=image.x+(image.w-1)/2,.y=image.y+image.h/2};
    assert(!kl_login_event(d,w,h,&e) && web->drag && !strcmp(value,"50"));
    canvas_ready(d);
    assert(web->pixels[16*220+110]==0);
    e.type=KL_CORE_EV_TOUCH_MOVE;
    e.x=image.x+3*(image.w-1)/4;
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"75"));
    canvas_ready(d);
    assert(web->drag && web->pixels[16*220+158]==0 && memcmp(initial,web->pixels,sizeof(initial)));
    save_screen("web-canvas-drag.pgm");
    e.type=KL_CORE_EV_TOUCH_UP;
    e.y=submit.y+submit.h/2;
    assert(!kl_login_event(d,w,h,&e) && d->web==web && !web->drag);
    canvas_ready(d);
    assert(!strcmp(value,"75") && web->pixels[16*220+158]==85 && memcmp(initial,web->pixels,sizeof(initial)));
    save_screen("web-canvas-adjusted.pgm");
    assert(!run_action(d,submit));
}

/* Fixed edits to synthetic volume and bookmark settings. */
static void adjust_web_range(kl_login *d,int bookmark) {
    web_form *web=d->web;
    assert(web && web->count==2 && is(web->items,"range") && is(web->items+1,"submit"));
    const char *value=web->items[0].value;
    range_layout g=range_geometry(web->items[0].cell);
    box submit=web->items[1].cell;
    assert(!strcmp(value,"50") && g.span>40 && g.minus.x>0 && g.plus.x+g.plus.w<(int)screen.xres);
    assert(g.rail.y+g.rail.h<submit.y && submit.y+submit.h<=(int)screen.yres);
    assert((web->overlay!=NULL)==bookmark);
    if (bookmark) {
        assert(web->pixels && web->iw==220 && web->ih==72 && web->ow==36);
        assert(web->image.w>40 && web->image.y+web->image.h<g.rail.y);
    } else if (web->pixels) check_web_image(web,g.rail.y);
    save_screen(bookmark?"web-overlay.pgm":"web-range.pgm");
    assert(!run_action(d,g.minus) && !strcmp(value,"45"));
    assert(!run_action(d,g.plus) && !strcmp(value,"50"));
    int w=screen.xres,h=screen.yres;
    kl_core_event e={.type=KL_CORE_EV_TOUCH_DOWN,.x=g.left+g.span/4,.y=g.rail.y+g.rail.h/2};
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"25"));
    e.type=KL_CORE_EV_TOUCH_CANCEL;
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"50") && !web->drag);
    if (bookmark) {
        /* Grabbing off-centre must not change the value. Pinching or
           cancelling restores the original, even after reaching an edge. */
        box image=web->image, strip=overlay_geometry(web,image);
        assert(strip.w>4 && strip.w<image.w);
        int offset=strip.w/4, span=image.w-strip.w;
        assert(strip.x==image.x+(span+1)/2);
        e=(kl_core_event){.type=KL_CORE_EV_TOUCH_DOWN,.x=strip.x+offset,.y=image.y+image.h/2};
        assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"50"));
        e.type=KL_CORE_EV_TOUCH_MOVE;
        e.x=image.x;
        assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"0"));
        assert(overlay_geometry(web,image).x==image.x);
        e.x=image.x+image.w-1;
        assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"100"));
        assert(overlay_geometry(web,image).x==image.x+span);
        e.type=KL_CORE_EV_TOUCH_CANCEL;
        assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"50") && !web->drag);
        g.left=image.x+offset;
        g.span=span;
    }
    e.type=KL_CORE_EV_TOUCH_DOWN;
    e.x=g.left+g.span/2;
    assert(!kl_login_event(d,w,h,&e));
    e.type=KL_CORE_EV_TOUCH_MOVE;
    e.x=g.left+3*g.span/4;
    assert(!kl_login_event(d,w,h,&e) && !strcmp(value,"75"));
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
    e.type=KL_CORE_EV_TOUCH_UP;
    e.y=submit.y+submit.h/2;
    assert(!kl_login_event(d,w,h,&e));
    assert(d->web==web && !web->drag && !d->bytes && d->edit<0 && !strcmp(value,"75"));
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
    save_screen(bookmark?"web-overlay-adjusted.pgm":"web-range-adjusted.pgm");
    assert(!run_action(d,submit));
}

static void form_login(kl_login *d) {
    if (!d->web) fprintf(stderr,"device: %s\n",d->notice);
    int original_state=d->signed_in;
    assert(d->web && d->web->count==3 && !d->phone && !*d->qr && *d->host);
    assert(kl_login_wait(d)>=1000 && is(d->web->items,"email") &&
           is(d->web->items+1,"password") && is(d->web->items+2,"submit"));
    assert(!run_action(d,d->web->items[0].cell) && d->edit==0);
    assert(!run_action(d,submit_key(d,"test@example.invalid")) && d->edit<0 && !*d->entry.text);
    assert(!run_action(d,d->web->items[1].cell) && d->edit==1);
    kl_core_text_keyboard_layout g;
    assert(!kl_core_text_keyboard_geometry_with_options(&d->entry,screen.xres,screen.yres,keyboard(d),&g));
    assert(!g.paste.w && !g.modes[KL_CORE_TEXT_PINYIN].w);
    assert(!run_action(d,g.space) && !strcmp(d->entry.text," "));
    assert(!run_action(d,d->back) && d->edit<0 && !*d->entry.text && !*d->web->items[1].value);
    assert(!run_action(d,d->web->items[1].cell));
    box done=submit_key(d,"local-secret");
    d->redraw=1;
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
    save_screen("web-password.pgm");
    assert(!run_action(d,done) && d->edit<0 && !*d->entry.text);
    save_screen("web-device.pgm");
    assert(!run_action(d,d->web->items[2].cell));
    if (getenv("KL_TEST_DEVICE_CANVAS")) {
        assert(d->signed_in==original_state && !*d->entry.text);
        adjust_web_canvas(d);
        if (getenv("KL_TEST_DEVICE_CANVAS_NEXT")) {
            /* Only the artwork session should carry over, never the previous
               slider value or a tap on the previous form's submit button. */
            assert(d->signed_in==original_state && !*d->entry.text);
            canvas_ready(d);
            web_form *next=d->web;
            assert(next->canvas.active && next->count==2 && next->iw==220 && next->ih==72);
            assert(is(next->items,"range") && !strcmp(next->items[0].value,"50"));
            assert(is(next->items+1,"submit") && next->pixels[16*220+110]==85);
            save_screen("web-canvas-next.pgm");
            assert(!run_action(d,next->items[1].cell));
        }
    } else if (getenv("KL_TEST_DEVICE_RANGE") || getenv("KL_TEST_DEVICE_OVERLAY")) {
        assert(d->signed_in==original_state && !*d->entry.text);
        adjust_web_range(d,getenv("KL_TEST_DEVICE_OVERLAY")!=NULL);
    } else if (getenv("KL_TEST_DEVICE_POINT")) {
        assert(d->signed_in==original_state && !*d->entry.text);
        select_web_point(d);
    } else if (getenv("KL_TEST_DEVICE_TWO_STEP")) {
        int image=getenv("KL_TEST_DEVICE_IMAGE")!=NULL;
        assert(d->web && d->web->count==3 && !*d->entry.text);
        assert(d->signed_in==original_state);
        assert(is(d->web->items,"number") && is(d->web->items+1,"submit")
               && is(d->web->items+2,"submit"));
        if (image) check_web_image(d->web,d->web->items[0].cell.y);
        else assert(!d->web->pixels);
        save_screen("web-second-step.pgm");
        assert(!run_action(d,d->web->items[0].cell) && d->edit==0);
        if (image) {
            assert(!kl_core_text_keyboard_geometry_with_options(&d->entry,screen.xres,screen.yres,keyboard(d),&g));
            check_web_image(d->web,g.panel.y);
            save_screen("web-image-entry.pgm");
        }
        assert(!run_action(d,submit_key(d,"05769128")) && d->edit<0 && !*d->entry.text);
        assert(!run_action(d,d->web->items[1].cell));
    }
}

static int open_website(kl_login *d) {
    /* Three ways to open the page above two confirmation actions. */
    assert(d->device.x==d->submit.x && d->submit.x+d->submit.w<d->cookie.x);
    assert(d->companion.w && d->assist.x+d->assist.w<d->companion.x);
    assert(abs((d->companion.x+d->companion.w)-(d->cookie.x+d->cookie.w))<=1);
    assert(d->device.x+d->device.w<d->assist.x && d->device.y+d->device.h<d->submit.y);
    assert(d->cookie.y+d->cookie.h<=(int)screen.yres);
    if (!getenv("KL_TEST_ASSIST")) {
        assert(!run_action(d,d->device));
        return 1;
    }
    save_screen("assist-choice.pgm");
    int offline=getenv("KL_TEST_ASSIST_OFFLINE")!=NULL;
    if (!offline) {
        int64_t until=login_ms()+5000;
        while (!assist_ready() && login_ms()<until) poll(NULL,0,25);
        assert(assist_ready());
    }
    int signed_in=d->signed_in;
    assert(!run_action(d,d->assist) && d->phone==PHONE_WEB && !d->browser.snapshot);
    assert(d->assist_state==(offline?ASSIST_OFFLINE:ASSIST_CONFIRM));
    save_screen(offline?"assist-offline.pgm":"assist-prompt.pgm");
    // Leaving the disclosure never opens the browser or consumes the listener.
    assert(!run_action(d,d->back) && !d->assist_state && d->phone==PHONE_WEB);
    assert(!run_action(d,d->assist));
    assert(!run_action(d,d->assist_action));
    if (offline) {
        assert(d->assist_state==ASSIST_OFFLINE && d->phone==PHONE_WEB);
        assert(!run_action(d,d->back) && d->phone==PHONE_WEB && d->signed_in==signed_in);
        puts("assistant offline, browser not requested");
        return 0;
    }
    if (getenv("KL_TEST_ASSIST_DROP")) {
        assert(!d->assist_state && !d->browser.snapshot && !d->web && !d->phone);
        assert(!*d->host && !*d->entry.text && d->signed_in==signed_in && d->unverified);
        assert(d->notice && strstr(d->notice,"电脑连接已断开"));
        save_screen("assist-drop.pgm");
        puts("assistant disconnected, original account retained");
        return 0;
    }
    assert(d->assist_state==ASSIST_ACTIVE && d->browser.snapshot && !d->phone);
    return 1;
}

static void generic_engine(const char *source) {
    int forms=getenv("KL_TEST_DEVICE_LOGIN")!=NULL;
    int replace=getenv("KL_TEST_ASSIST_REPLACE")!=NULL;
    for (int attempt=0;attempt<(replace?3:2);++attempt) {
        kl_login *d=kl_login_open(app.program,app.worker_state,source,"独立站");
        assert(d);
        while (d->job.pid) {
            poll(NULL,0,10);
            assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
        }
        assert(d->confirm && d->signed_in==(attempt==2) && !kl_login_paint(d,&screen,app.reader.chrome));
        assert(!run_action(d,d->submit) && d->count==5);
        assert(!run_action(d,d->fields[0].cell) && d->phone==PHONE_WEB);
        assert(strstr(d->host,"login.example.invalid:")==d->host);
        if (!open_website(d)) {
            kl_login_close(&d);
            return;
        }
        if (getenv("KL_TEST_DEVICE_UNSUPPORTED")) {
            assert(!d->web && !d->browser.snapshot && !d->signed_in);
            assert(d->notice && strstr(d->notice,"本机不支持此登录页"));
            kl_login_close(&d);
            puts("unsupported form refused");
            return;
        }
        assert(forms ? d->web!=NULL : d->browser.snapshot!=NULL);
        if (!attempt) {
            assert(run_action(d,d->back)==KL_LOGIN_CANCEL);
        } else {
            if (forms) form_login(d);
            else engine_login(d);
            if (attempt==2) {
                assert(d->signed_in && d->unverified && strstr(d->notice,"网站未确认登录"));
                save_screen("assist-rejected.pgm");
            } else assert(d->signed_in && d->notice && !strcmp(d->notice,"授权已保存"));
            assert(!run_action(d,d->fields[1].cell) && d->signed_in);
            if (attempt==2) puts("previous session rechecked after rejection");
            puts("independent browser cancellation, verification and new worker passed");
        }
        kl_login_close(&d);
    }
}

static void device_tests(kl_login *d) {
    const char *window=getenv("KL_TEST_DEVICE_WINDOW");
    while (d->page && !d->fields[18].cell.h) assert(!run_action(d,d->prev));
    assert(!run_action(d,d->fields[18].cell) && d->phone==PHONE_WEB);
    assert(strstr(d->host,"login.example.invalid:")==d->host);
    field *source=d->fields;
    int page=d->page;
    if (!open_website(d)) {
        assert(d->fields==source && d->page==page && d->signed_in);
        return;
    }
    if (getenv("KL_TEST_DEVICE_UNSUPPORTED")) {
        assert(!d->web && !d->phone && d->signed_in && d->unverified);
        assert(d->notice && strstr(d->notice, getenv("KL_TEST_BROWSER_OOM") ?
                                    "内存不足" : "本机不支持此登录页"));
        assert(!*d->host && !*d->entry.text && d->fields==source && d->page==page);
        save_screen("web-unsupported.pgm");
        puts("unsupported webpage kept the original account and source form");
        return;
    }
    if (window && !strcmp(window,"cancel")) {
        /* The new script has already written its draft, but no input or
           identity check has happened. The last verified window must win. */
        assert(d->web && d->web->count==3 && d->signed_in);
        save_screen("web-cancel.pgm");
        assert(run_action(d,d->back)==KL_LOGIN_CANCEL);
        puts("unsubmitted replacement window cancelled");
        return;
    }
    if (getenv("KL_TEST_DEVICE_ENGINE")) engine_login(d);
    else form_login(d);
    if (window && !strcmp(window,"reject")) {
        assert(!d->web && d->signed_in && d->unverified);
        assert(d->notice && strstr(d->notice,"网站未确认登录"));
        save_screen("web-rejected.pgm");
        puts("rejected replacement kept the original window");
        return;
    }
    if (getenv("KL_TEST_ASSIST_EARLY")) {
        assert(d->signed_in && d->unverified && strstr(d->notice,"网站未确认登录"));
        save_screen("assist-early.pgm");
        puts("empty session refused");
        return;
    }
    if (!d->notice || strcmp(d->notice,"授权已保存")) fprintf(stderr,"web: %s\n",d->notice?d->notice:"retry");
    assert(!d->web && !d->bytes && !*d->host && d->signed_in && !strcmp(d->notice,"授权已保存"));
    assert(d->fields==source && d->page==page && strcmp(source[0].value,"test@example.invalid") &&
           strcmp(source[1].value,"local-secret"));
    save_screen("web-saved.pgm");
    /* Field 19 replaces the site's authorization with source settings. */
    if (!window) {
        while (!d->fields[19].cell.h && d->page+1<d->pages) assert(!run_action(d,d->next));
        assert(!run_action(d,d->fields[19].cell) && d->signed_in && !strcmp(d->notice,"书源设置已保存"));
    }
    puts("on-device form, private input, saved authorization and source isolation passed");
}

// Emit only a disposable loopback page address for the isolated guest test.
// Production never writes the PIN, URL or QR to a file.
static void browser_confirm(kl_login *d,const char *mode,int cancel) {
    int w=screen.xres,h=screen.yres;
    enum phone_mode phone=d->phone;
    assert(d->authorize.w && d->authorize.h && d->authorize.x+d->authorize.w<=w);
    assert(!run_action(d,d->authorize) && d->portal.active);
    int64_t until=login_ms()+45000;
    while (!*d->portal.address) {
        if (d->portal.error) fprintf(stderr,"portal error: %s\n",d->portal.error);
        assert(!d->portal.error && login_ms()<until);
        poll(NULL,0,25);
        assert(!kl_login_event(d,w,h,NULL));
    }
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
    assert(!strncmp(d->portal.address,"http://127.0.0.1:",17) && strlen(d->portal.pin)==8);
    if (cancel) {
        if (cancel==2) {
            wifi_unavailable=1;
            d->portal.checked=0;
            assert(!kl_login_event(d,w,h,NULL));
            assert(d->portal.error && !d->portal.job.pid && !*d->portal.pin);
            wifi_unavailable=0;
        }
        assert(!run_action(d,d->back) && !d->portal.active && !d->portal.job.pid);
        assert(d->phone==phone && d->authorize.w && *d->target && !*d->portal.pin);
        return;
    }
    if (phone==PHONE_SCAN) save_screen("browser-portal.pgm");
    FILE *f=fopen("portal.tmp","w");
    assert(f);
    fprintf(f,"%s %s %s\n",mode,d->portal.address,d->portal.pin);
    assert(!fclose(f) && !rename("portal.tmp","portal.txt"));
    int action=KL_LOGIN_WAIT;
    while (!action && (d->portal.active || (d->job.pid && !d->phone && !waiting_form(d)))) {
        assert(!d->portal.error && login_ms()<until);
        poll(NULL,0,35);
        action=kl_login_event(d,w,h,NULL);
    }
    assert(!d->portal.job.pid && !*d->portal.pin);
    if (!strcmp(mode,"approved")) assert(action==KL_LOGIN_SUCCESS && d->signed_in);
    else assert(!action && !kl_login_paint(d,&screen,app.reader.chrome));
}

static void phone_reading_tick(kl_login *d,int64_t until) {
    if (d->portal.error) fprintf(stderr,"reading error: %s\n",d->portal.error);
    assert(!d->portal.error && login_ms()<until);
    struct pollfd incoming={kl_login_reading_fd(d),POLLIN,0};
    assert(poll(&incoming,1,kl_login_wait(d))>=0);
    assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
}

static void await_reading_reply(kl_worker *job) {
    int ready;
    int64_t until=login_ms()+20000;
    while (!(ready=kl_worker_poll(job))) {
        assert(login_ms()<until);
        poll(NULL,0,10);
    }
    assert(ready>0);
}

void render_test_book(const kl_selection *selected,kl_content_mode mode) {
    kl_book book={0};
    strcpy(book.source,selected->source);
    strcpy(book.book_url,selected->book_url);
    strcpy(book.toc_url,selected->toc);
    strcpy(book.reading_name,selected->title);
    strcpy(book.reading_author,selected->author);
    kl_worker job={0};
    assert(!kl_book_request_toc(&book,0,0,&job,app.program,app.worker_state));
    await_reading_reply(&job);
    assert(!kl_book_take_toc(&book,&job) && book.linear_count==2);
    kl_worker_close(&job);
    kl_core_reader_style style;
    kl_core_reader_style_default(&style,app.font,42);
    style.ppi=app.ppi;
    for (size_t i=0;i<2;++i) {
        assert(!kl_book_request(&book,i,mode,&job,app.program,app.worker_state,0));
        await_reading_reply(&job);
        prepared_chapter chapter={0};
        assert(!prepare_chapter(&chapter,&job,&style,screen.xres,screen.yres,app.menu_font,
                                app.font,book.chapters[i].name,0));
        kl_worker_close(&job);
        assert(strstr(chapter.text,i ? "海岛来信第2章" : "海岛来信第1章"));
        assert(!kl_core_reader_render_body(&chapter.reader,screen.render_buffer,screen.line_length));
        if (mode==KL_CONTENT_READ) save_screen(i ? "input-online-2.pgm" : "input-online-1.pgm");
        else save_screen(i ? "input-offline-2.pgm" : "input-offline-1.pgm");
        release_prepared(&chapter);
    }
    kl_book_close(&book);
}

static int read_shared_entry(const char *json,size_t n,void *opaque) {
    kl_book *book=opaque;
    char id[33],binding[33],path[128];
    assert(!book->source[0]);
    assert(!kl_core_json_str(json,n,"id",id,sizeof(id)));
    assert(!kl_core_json_str(json,n,"bindingId",binding,sizeof(binding)));
    assert(!kl_core_json_str(json,n,"source",book->source,sizeof(book->source)));
    assert(!kl_core_json_str(json,n,"bookUrl",book->book_url,sizeof(book->book_url)));
    assert(!kl_core_json_str(json,n,"tocUrl",book->toc_url,sizeof(book->toc_url)));
    assert(!kl_core_json_str(json,n,"name",book->reading_name,sizeof(book->reading_name)));
    assert(!kl_core_json_str(json,n,"author",book->reading_author,sizeof(book->reading_author)));
    assert(!kl_book_position_path(path,sizeof(path),"progress",id,binding));
    kl_worker job={0};
    assert(!kl_book_request_toc(book,1,0,&job,app.program,app.worker_state));
    await_reading_reply(&job);
    assert(!kl_book_take_toc(book,&job));
    kl_worker_close(&job);
    kl_position saved;
    size_t index=kl_book_position(book,path,&saved);
    assert(index==1 && !saved.anchor && !strcmp(kl_chapter_label(&book->chapters[index]),"第2章"));
    size_t next=kl_book_adjacent_chapter(book,index,1);
    assert(next==2 && !kl_book_request(book,next,KL_CONTENT_REFRESH,&job,app.program,app.worker_state,0));
    await_reading_reply(&job);
    size_t length;
    char *content=kl_book_take_content(&job,&length);
    assert(content && length && strstr(content,"海岛来信第3章"));
    free(content);
    kl_worker_close(&job);
    return 0;
}

static void phone_reading_tests(kl_login *d) {
    int previously_signed=d->signed_in;
    wifi_unavailable=1;
    assert(!run_action(d,d->companion) && d->portal.error && !d->portal.job.pid);
    assert(!run_action(d,d->back) && !d->portal.active && d->job.pid);
    wifi_unavailable=0;
    assert(!run_action(d,d->companion) && d->portal.reading);
    int64_t until=login_ms()+160000;
    while (!*d->portal.pairing) phone_reading_tick(d,until);
    assert(!d->job.pid && !d->fields && !*d->target && !d->portal.receipt);
    /* The launcher supplies a private tmpfs. Never print or capture this QR. */
    FILE *out=fopen("portal.tmp","wx");
    assert(out && fprintf(out,"%s\n",d->portal.pairing)>0);
    assert(!fclose(out) && !rename("portal.tmp","portal.txt"));
    while (!d->portal.connected) phone_reading_tick(d,until);
    assert(!*d->portal.pairing && !d->portal.qr[0]);
    save_screen("reading-connected.pgm");
    if (getenv("KL_TEST_PHONE_SHELF")) {
        while (!d->portal.reviewing) phone_reading_tick(d,until);
        assert(d->portal.selected==2 && !d->portal.job.pid && d->approve.w);
        save_screen("reading-review.pgm");
        FILE *done=fopen("review.ready","wx");
        assert(done && !fclose(done));
        while (access("phone.stopped",F_OK)) {assert(login_ms()<until);poll(NULL,0,50);}
        assert(!run_action(d,d->approve) && d->portal.importing);
        while (d->portal.importing) phone_reading_tick(d,until);
        assert(!d->portal.error && d->portal.completed==2);
        save_screen("reading-import.pgm");
        assert(!strcmp(d->portal.results[0],"已定位章节"));
        assert(!strcmp(d->portal.results[1],"未能匹配"));
        assert(run_action(d,d->approve)==KL_LOGIN_SHELF);
        kl_book book={0};
        kl_worker job={0};
        const char request[]="{\"op\":\"shelf\"}";
        assert(!kl_worker_start(&job,app.program,app.worker_state,request,sizeof(request)-1));
        await_reading_reply(&job);
        assert(!kl_core_json_array_view(job.reply,job.length,"result",read_shared_entry,&book));
        assert(*book.source);
        kl_book_close(&book);
        kl_worker_close(&job);
        return;
    }
    int w=screen.xres,h=screen.yres;
    phone_chapter *c=&d->portal.chapter;
    for (int i=0;i<2;++i) {
        until=login_ms()+160000;
        const char *expected=i?"海岛来信 第二章":"海岛来信 第一章";
        while (strcmp(c->title,expected)) phone_reading_tick(d,until);
        assert(c->body && strstr(c->body,i?"第二章正文":"第一章正文") &&
               !strstr(c->body,"不可见内容") && !strstr(c->body,i?"第一章正文":"第二章正文"));
        assert(strstr(c->body,"第80段") && c->layout.page_count>1 && c->page==0);
        save_screen(i?"reading-second.pgm":"reading-first.pgm");
        assert(!run_action(d,(box){w*3/4,h/2,2,2}) && c->page==1);
        kl_core_event e={.type=KL_CORE_EV_KEY,.value=1,.code=KEY_PAGEUP};
        assert(!kl_login_event(d,w,h,&e) && !c->page);
        assert(!kl_login_paint(d,&screen,app.reader.chrome));
        e.type=KL_CORE_EV_TOUCH_DOWN; e.x=w*3/4; e.y=h/2;
        assert(!kl_login_event(d,w,h,&e));
        e.type=KL_CORE_EV_TOUCH_UP; e.x=w/4;
        assert(!kl_login_event(d,w,h,&e) && c->page==1);
        assert(!kl_login_paint(d,&screen,app.reader.chrome));
        FILE *ack=fopen(i?"chapter2.ok":"chapter1.ok","wx");
        assert(ack && !fclose(ack));
    }
    until=login_ms()+30000;
    while (!d->portal.error) phone_reading_tick(d,until);
    assert(!c->body && !c->layout.pages && !d->portal.connected && !d->portal.job.pid);
    save_screen("reading-stopped.pgm");
    assert(d->signed_in==previously_signed && run_action(d,d->back)==KL_LOGIN_CANCEL);
}

static void phone_tests(kl_login *d) {
    assert(d->confirm && !run_action(d,d->submit) && d->count==29);
    for (int i=0;i<d->pages && !d->fields[21].cell.h;++i) assert(!run_action(d,d->next));
    assert(!run_action(d,d->fields[21].cell));
    if (!d->phone) fprintf(stderr,"scan: %s\n",d->notice);
    assert(d->phone==PHONE_SCAN && !strcmp(d->host,"www.jjwxc.net"));
    save_screen("scan-qr.pgm");
    if (getenv("KL_TEST_PORTAL")) {
        browser_confirm(d,"scan",1);
        browser_confirm(d,"scan",2);
        browser_confirm(d,"scan",0);
    } else assert(!run_action(d,d->submit));
    if (strcmp(d->notice,"授权已保存")) fprintf(stderr,"check: %s\n",d->notice);
    assert(d->signed_in && !d->phone && !strcmp(d->notice,"授权已保存"));
    save_screen("verified.pgm");
    while (d->page && !d->fields[18].cell.h) assert(!run_action(d,d->prev));
    assert(!run_action(d,d->fields[18].cell) && d->phone==PHONE_WEB);
    save_screen("web-qr.pgm");
    if (getenv("KL_TEST_PORTAL")) browser_confirm(d,"web",0);
    else assert(!run_action(d,d->submit));
    if (!d->notice || !strstr(d->notice,"需要 Cookie")) fprintf(stderr,"web: %s\n",d->notice);
    assert(d->signed_in && d->unverified && strstr(d->notice,"需要 Cookie"));
    save_screen("web-unverified.pgm");
    // The standard replay exercises only the phone flow. Test manual
    // authorization exclusively with the isolated HTTPS fixture.
    if (!getenv("KL_TEST_SITE_COOKIE")) {
        if (getenv("KL_TEST_DEVICE_LOGIN") || getenv("KL_TEST_DEVICE_ENGINE")) device_tests(d);
        return;
    }
    assert(!run_action(d,d->fields[18].cell) && d->phone==PHONE_WEB && strstr(d->host,"login.example.invalid:")==d->host);
    assert(!run_action(d,d->cookie) && cookie_editor(d) && d->entry.max_bytes==512);
    kl_core_text_keyboard_layout g;
    assert(!kl_core_text_keyboard_geometry_with_options(&d->entry,screen.xres,screen.yres,keyboard(d),&g));
    assert(!g.modes[KL_CORE_TEXT_PINYIN].w && (!g.paste.w || !run_action(d,g.paste)) && !*d->entry.text);
    assert(!run_action(d,submit_key(d,"Pwd=invalid")) && d->cookie_error);
    assert(!run_action(d,d->back) && !*d->entry.text && d->edit<0 && d->phone==PHONE_WEB);
    assert(!run_action(d,d->cookie) && cookie_editor(d));
    assert(kl_core_text_input_set(&d->entry,"sessionid")>0);
    assert(!run_action(d,g.space) && !strcmp(d->entry.text,"sessionid="));
    box submit=submit_key(d,"fake-pair-01");
    d->redraw=1;
    assert(!kl_login_paint(d,&screen,app.reader.chrome));
    save_screen("web-cookie.pgm");
    assert(!run_action(d,submit) && !*d->entry.text && !d->phone);
    if (strcmp(d->notice,"授权已保存")) fprintf(stderr,"site: %s\n",d->notice);
    assert(d->signed_in && !strcmp(d->notice,"授权已保存"));
    save_screen("cookie-verified.pgm");
    assert(!run_action(d,d->fields[18].cell) && d->phone==PHONE_WEB);
    assert(!run_action(d,d->cookie) && cookie_editor(d));
    assert(!run_action(d,submit_key(d,"sessionid=expired")) && !*d->entry.text && !d->phone);
    assert(d->signed_in && d->unverified && strstr(d->notice,"Cookie 验证未通过"));
    save_screen("cookie-rejected.pgm");
    while (!d->fields[19].cell.h && d->page+1<d->pages) assert(!run_action(d,d->next));
    assert(!run_action(d,d->fields[19].cell) && d->signed_in && !strcmp(d->notice,"书源设置已保存"));
    puts("scan, browser isolation, manual session binding and independent logout passed");
    if (getenv("KL_TEST_DEVICE_LOGIN") || getenv("KL_TEST_DEVICE_ENGINE")) device_tests(d);
}

static void web_poll(const char *source) {
    kl_login *d=kl_login_open(app.program,app.worker_state,source,"网站授权");
    assert(d);
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(!d->signed_in && d->confirm && !kl_login_paint(d,&screen,app.reader.chrome));
    assert(!run_action(d,d->submit) && d->count==1);
    assert(!run_action(d,d->fields[0].cell) && d->phone==PHONE_WEB);
    browser_confirm(d,"pending",0);
    assert(!d->signed_in && d->unverified);
    assert(!run_action(d,d->fields[0].cell) && d->phone==PHONE_WEB);
    browser_confirm(d,"approved",0);
    kl_login_close(&d);
    puts("website verification, premature confirmation and retry passed");
}

static void web_code(const char *source) {
    for (int pass=0;pass<3;++pass) {
        kl_login *d=kl_login_open(app.program,app.worker_state,source,"网页授权");
        assert(d);
        while (d->job.pid) {
            poll(NULL,0,10);
            assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
        }
        assert(!d->signed_in && d->confirm && !kl_login_paint(d,&screen,app.reader.chrome));
        assert(!run_action(d,d->submit) && d->count==1);
        assert(!run_action(d,d->fields[0].cell) && d->phone==PHONE_CODE);
        assert(!run_action(d,d->submit) && d->edit==MAX_FIELDS);
        if (!pass) {
            assert(!run_action(d,submit_key(d,"a b")) && d->edit==MAX_FIELDS);
            assert(!run_action(d,d->back) && d->edit<0 && d->phone==PHONE_CODE);
            assert(run_action(d,d->back)==KL_LOGIN_CANCEL);
        } else if (pass==1) {
            d->deadline=seconds();
            assert(kl_login_event(d,screen.xres,screen.yres,NULL)==KL_LOGIN_CANCEL);
        } else {
            assert(!run_action(d,d->back));
            save_screen("code-qr.pgm");
            if (getenv("KL_TEST_PORTAL")) browser_confirm(d,"code",0);
            else assert(!run_action(d,d->submit));
            assert(d->edit==MAX_FIELDS && d->phone==PHONE_CODE);
            box submit=submit_key(d,"test-code");
            d->redraw=1;
            assert(!kl_login_paint(d,&screen,app.reader.chrome));
            save_screen("web-code.pgm");
            assert(run_action(d,submit)==KL_LOGIN_SUCCESS);
        }
        kl_login_close(&d);
    }
    puts("authorization code, keyboard, cancellation, timeout and exchange passed");
}

static void sample_account(const char *name) {
    kl_login *d=login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,name,0);
    save_screen("sources.pgm");
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->confirm && !kl_login_paint(d,&screen,app.reader.chrome));
    assert(!run_action(d,d->submit));
    assert(d->count==29 && d->pages>=1);
    save_screen("form.pgm");
    for (int i=1;i<d->pages;++i) assert(!run_action(d,d->next));
    assert(d->fields[28].cell.h);
    save_screen("last.pgm");
    while (d->page) assert(!run_action(d,d->prev));
    for (int i=0;i<2;++i) {
        assert(!run_action(d,d->fields[i].cell) && d->edit==i);
        box submit=submit_key(d,i?"only-local":"demo@example.invalid");
        d->redraw=1;
        assert(!kl_login_paint(d,&screen,app.reader.chrome));
        if (i) save_screen("password.pgm");
        assert(!run_action(d,submit));
    }
    assert(run_action(d,d->fields[2].cell)==KL_LOGIN_SUCCESS);
    kl_login_close(&d);
}

static void wait_reader_request(void) {
    int64_t until=login_ms()+45000;
    while (app.worker.pid) {
        assert(login_ms()<until);
        poll(NULL,0,10);
        finish_request(&app);
    }
}

static void reader_login_layout(void) {
    kl_book book={.source="test.legado.json",.book_url="local",.linear_count=2,.new_count=1};
    app.book=&book;
    app.reader.width=screen.xres;
    app.reader.height=screen.yres;
    for (int i=0;i<2;i++) {
        book.count=i?2:0;
        failure_layout l=arrange_failure(&app);
        assert(l.retry.x+l.retry.w<screen.xres && l.retry.y+l.retry.h<screen.yres);
        assert(failure_hit(&l,l.retry.x+l.retry.w/2,l.retry.y+l.retry.h/2)==OPEN_RETRY);
        if (i) assert(l.directory.w && l.directory.x+l.directory.w<l.retry.x);
        else assert(!l.directory.w);
    }
    toc_layout t=arrange_toc(&app);
    assert(t.update.w>0 && t.refresh.w>0 && t.update.x+t.update.w<t.refresh.x &&
           t.refresh.x+t.refresh.w<t.updates.x && t.refresh.y+t.refresh.h<t.rows.y);
    assert(t.download.w>0 && t.download.x+t.download.w<t.update.x);
    kl_download_task task={.state=KL_DOWNLOAD_FAILED,.error="SOURCE_LOGIN_CHECK_FAILED"};
    assert(!strcmp(toc_download_label(&task,0),"登录续传"));
    task.updates=1;
    assert(!strcmp(toc_download_label(&task,1),"登录续传"));
    assert(!strcmp(toc_download_label(&task,0),"下载整本"));
    task.updates=0;
    const char *ordinary[]={"NETWORK_FAILED","RATE_LIMITED","SOURCE_LOGIN_UNAVAILABLE"};
    for (size_t j=0;j<sizeof(ordinary)/sizeof(*ordinary);++j) {
        strcpy(task.error,ordinary[j]);
        assert(!strcmp(toc_download_label(&task,0),"重试下载"));
    }
    int x=screen.xres-kl_core_ui_unit(screen.xres,98),y=kl_core_ui_unit(screen.xres,45);
    assert(kl_reader_menu_hit(&app.reader,x,y,1,KL_OFFLINE_LOGIN)==KL_MENU_DOWNLOAD);
    app.book=NULL;
}

static worker_job refresh_case;
static size_t login_anchor;
static int download_case,window_case;

static void reader_queue(void) {
    static kl_downloads downloads;
    static char id[33],binding[33],path[128];
    size_t len=0;
    char *json=kl_read_text("book.json",65536,&len);
    assert(json && !kl_core_json_str(json,len,"id",id,sizeof(id)));
    assert(!kl_core_json_str(json,len,"bindingId",binding,sizeof(binding)));
    free(json);
    assert(!mkdir("progress",0700));
    assert(!kl_book_position_path(path,sizeof(path),"progress",id,binding));
    app.position=path;
    app.shelf_id=id;
    app.shelf_binding=binding;
    app.shelf_title=app.book->reading_name;
    downloads=(kl_downloads){.program=app.program,.state=app.worker_state,.progress="progress"};
    app.downloads=&downloads;
}

static void expire_reader_download(void) {
    kl_download_task *task=reader_download(&app,1);
    assert(task && reader_offline_state(&app)==KL_OFFLINE_AVAILABLE);
    if (window_case) assert(!kl_download_prepare(app.downloads,task,2));
    else assert(reader_download_action(&app)==KL_OFFLINE_DOWNLOADING);
    run_download(app.downloads,task);
    assert(kl_download_needs_login(task) && task->done==1 && task->total==2);
    assert(!app.prefetch_attempted);
    prefetch_next(&app);
    assert(!app.worker.pid && !app.prefetch_attempted);
    assert(reader_offline_state(&app)==KL_OFFLINE_LOGIN && !app.request_failed);
    assert(!strcmp(toc_download_label(task,0),"登录续传"));
    assert(!paint(&app,&screen,1,READER_MENU,PAINT_SCENE));
    save_screen("input-download-menu.pgm");
    assert(!paint_toc(&app,&screen,0,KL_CORE_EINK_UI));
}

static void retry_reader_case(int after_cancel) {
    if (download_case) {
        if (window_case==after_cancel) toggle_download(&app,0);
        else assert(reader_download_action(&app)==KL_OFFLINE_LOGIN);
        assert(app.download_login);
    } else if (refresh_case) select_refresh(&app,refresh_case);
    else retry_reading(&app);
    assert(app.login);
}

static kl_login *login_during_read(const char *source) {
    static kl_book book;
    static kl_settings_menu settings;
    kl_core_font_close(app.reader.chrome);
    app.reader.chrome=NULL;
    app.book=&book;
    app.settings=&settings;
    app.next_status_check=UINT64_MAX;
    assert(!kl_book_open(&book,"book.json") && !strcmp(source,book.source));
    const char *where=getenv("KL_TEST_READ_STAGE");
    window_case=where && !strcmp(where,"window");
    download_case=window_case || (where && !strcmp(where,"download"));
    if (download_case) reader_queue();
    assert(!open_reading(&app,NULL,0,screen.xres,screen.yres));
    wait_reader_request();
    int opening=where && (!strcmp(where,"toc") || !strcmp(where,"first"));
    if (opening) {
        assert(opening_failed(&app) && !app.content && app.current==SIZE_MAX);
        assert(app.requested==(!strcmp(where,"toc")?SIZE_MAX:0));
    } else {
        assert(app.current==0 && app.content && strstr(app.content,"临海第一章"));
        size_t pages=app.reader.layout.page_count;
        assert(pages>1);
        for (size_t i=1;i<pages;++i) assert(turn_page(&app,1)==1 && app.reader.page==i);
        login_anchor=app.reader.anchor;
        assert(login_anchor && !save_position(&app));
        if (where && !strcmp(where,"refresh")) refresh_case=REFRESH_CHAPTER;
        if (where && !strcmp(where,"update")) refresh_case=REFRESH_TOC;
        if (!download_case) {
            if (refresh_case) select_refresh(&app,refresh_case);
            else assert(turn_page(&app,1)>0);
            wait_reader_request();
            assert(app.current==0 && app.requested==(refresh_case?0:1));
        }
    }
    if (download_case) expire_reader_download();
    else if (refresh_case) {
        assert(!app.request_failed && app.refresh_login==refresh_case);
        assert(!paint_toc(&app,&screen,0,KL_CORE_EINK_UI));
    } else {
        assert(app.login_required && app.request_failed);
        assert(!paint(&app,&screen,1,READER_TEXT,PAINT_SCENE));
    }
    save_screen("input-expired.pgm");
    retry_reader_case(0);
    while (app.login->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(app.login,screen.xres,screen.yres,NULL));
    }
    assert(!kl_login_completed(app.login,KL_LOGIN_CANCEL));
    finish_reader_login(&app,KL_LOGIN_CANCEL);
    assert(!app.login && !app.worker.pid && app.refresh_login==refresh_case);
    if (opening) assert(opening_failed(&app) && app.login_required && access(app.position,F_OK));
    else {
        assert(app.current==0 && app.reader.page+1==app.reader.layout.page_count && app.reader.anchor==login_anchor);
        assert(book.count==(window_case?3:2) && strstr(app.content,"临海第一章") && !strstr(app.content,"修订"));
        kl_position saved;
        assert(kl_book_position(&book,app.position,&saved)==0 && saved.anchor==login_anchor);
        if (download_case) {
            kl_download_task *task=reader_download(&app,0);
            assert(!app.download_login && kl_download_needs_login(task) && task->done==1);
        } else if (!refresh_case) assert(app.request_failed && app.login_required);
    }
    retry_reader_case(1);
    return app.login;
}

static void resume_after_phone_login(int action) {
    for (int i=0;i<1200 && access("phone-stopped",F_OK);++i) poll(NULL,0,50);
    assert(!access("phone-stopped",F_OK));
    finish_reader_login(&app,action);
    int turn=!download_case && !refresh_case && login_anchor;
    if (download_case) {
        kl_download_task *task=reader_download(&app,0);
        assert(!app.login && !app.download_login && !app.worker.pid && task);
        assert(task->state==KL_DOWNLOAD_QUEUED && task->done==1 && task->window==(window_case?2:0));
        run_download(app.downloads,task);
        assert(task->state==KL_DOWNLOAD_COMPLETE && task->done==2 && task->total==2);
        if (window_case) {
            assert(task->window==2 && task->first==0 && !kl_download_saved(task));
            assert(task->anchor && !strcmp(task->anchor,app.book->chapters[0].url));
        } else assert(kl_download_saved(task));
        assert(app.reader.page+1==app.reader.layout.page_count);
        puts("reader download resumed without moving");
    } else {
        assert(!app.login && app.worker.pid && app.job==refresh_case);
        if (turn) assert(app.requested==1 && app.direction==1);
        wait_reader_request();
    }
    assert(!app.login_required && !app.request_failed && !app.refresh_login && app.current==(size_t)turn);
    assert(app.content && strstr(app.content,turn?"临海第二章":"临海第一章"));
    if (refresh_case==REFRESH_CHAPTER) assert(strstr(app.content,"修订"));
    if (refresh_case==REFRESH_TOC) assert(app.book->count==3 && app.book->new_count==1);
    kl_position saved;
    assert(!save_position(&app));
    assert(kl_book_position(app.book,app.position,&saved)==(size_t)turn);
    assert(app.reader.anchor==((download_case || refresh_case)?login_anchor:0) && saved.anchor==app.reader.anchor);
    if (download_case || refresh_case==REFRESH_TOC) assert(!paint_toc(&app,&screen,0,KL_CORE_EINK_UI));
    else assert(!paint(&app,&screen,1,READER_TEXT,PAINT_SCENE));
    save_screen("input-resumed.pgm");
    if (download_case) {
        assert(!paint(&app,&screen,1,READER_TEXT,PAINT_SCENE));
        save_screen("input-same-page.pgm");
        kl_download_close(app.downloads);
    }
    close_reading(&app);
    kl_book_close(app.book);
    puts("reader login and chapter resume passed");
}

static void phone_input_test(const char *name) {
    int reading_login=getenv("KL_TEST_READ_LOGIN")!=NULL;
    kl_login *d=reading_login ? login_during_read(name) :
        login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,name,0);
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->confirm && !kl_login_paint(d,&screen,app.reader.chrome));
    assert(!run_action(d,d->submit));
    account_form form;
    assert(d->phone_input.w && account_fields(d,&form));
    if (getenv("KL_TEST_DOWNLOAD_LOGIN")) assert(!strcmp(d->title,"灯塔书库"));
    save_screen("input-form.pgm");
    wifi_unavailable=1;
    assert(!run_action(d,d->phone_input) && d->portal.error && !d->portal.job.pid);
    assert(!run_action(d,d->back) && !d->portal.active && account_fields(d,NULL));
    wifi_unavailable=0;
    int review=getenv("KL_TEST_CANCEL_INPUT") || getenv("KL_TEST_INPUT_REVIEW");
    /* Existing accounts must still require confirmation before replacement. */
    if (review) d->signed_in=1;
    if (getenv("KL_TEST_READ_SCRIPT")) {
        /* A nested request cannot expire the account on its own. */
        assert(reading_login && d->signed_in);
        review=1;
    }
    assert(!run_action(d,d->phone_input) && d->portal.input);
    int64_t until=login_ms()+150000;
    while (!*d->portal.pairing) phone_reading_tick(d,until);
    FILE *out=fopen("portal.tmp","wx");
    assert(out && fprintf(out,"%s\n",d->portal.pairing)>0);
    assert(!fclose(out) && !rename("portal.tmp","portal.txt"));
    if (!review) {
        while (!d->job.pid) phone_reading_tick(d,until);
        assert(!*d->portal.account && !*d->portal.password && d->portal.receipt);
        assert(!*form.account->value && !*form.password->value);
        int action=KL_LOGIN_WAIT;
        while (d->job.pid && !action && d->edit!=MAX_FIELDS) {
            assert(login_ms()<until);
            poll(NULL,0,10);
            action=kl_login_event(d,screen.xres,screen.yres,NULL);
        }
        assert(!d->portal.job.pid && !d->portal.receipt);
        const char *challenge_mode=getenv("KL_TEST_INPUT_CHALLENGE");
        if (challenge_mode) {
            assert(!action && d->job.pid && d->edit==MAX_FIELDS && !d->signed_in);
            assert(!kl_login_phone_source(d) && !*d->portal.account && !*d->portal.password && !*d->portal.pairing);
            assert(!kl_login_paint(d,&screen,app.reader.chrome));
            save_screen("input-challenge.pgm");
            /* The user still has to respond on Kindle after the phone disconnects. */
            while (access("phone-stopped",F_OK)) {
                assert(login_ms()<until);
                poll(NULL,0,50);
            }
            if (!strcmp(challenge_mode,"cancel")) {
                action=run_action(d,d->back);
                assert(action==KL_LOGIN_CANCEL && !kl_login_completed(d,action));
            } else {
                action=run_action(d,submit_key(d,!strcmp(challenge_mode,"wrong")?"0000":"3569"));
                assert(!*d->entry.text);
            }
            puts("Kindle challenge after disconnect passed");
        }
        if (getenv("KL_TEST_INPUT_REJECT") || (challenge_mode && strcmp(challenge_mode,"ok"))) {
            assert(action!=KL_LOGIN_SUCCESS && !d->signed_in && !kl_login_phone_source(d));
            kl_login_close(&d);
        } else {
            assert(action==KL_LOGIN_SUCCESS && d->signed_in && kl_login_phone_source(d));
            assert(!strcmp(kl_login_phone_source(d),name));
            if (reading_login) resume_after_phone_login(action);
            else check_phone_search(&d,&screen,app.reader.chrome,name);
        }
        puts("phone login result passed");
        return;
    }
    while (!d->portal.review) phone_reading_tick(d,until);
    assert(!d->portal.job.pid && !d->job.pid && d->signed_in);
    assert(!*form.account->value && !*form.password->value && !*d->portal.pairing);
    assert(!strcmp(d->portal.password,"only-local"));
    save_screen("input-review.pgm");
    /* The host checks that the old login state survives until approval. */
    while (access("phone-stopped",F_OK)) {
        assert(login_ms()<until);
        poll(NULL,0,100);
    }
    if (getenv("KL_TEST_CANCEL_INPUT")) {
        assert(!run_action(d,d->back) && !d->portal.active && !d->job.pid);
        assert(!*d->portal.password && !*d->portal.account && !*form.password->value);
    } else {
        assert(run_action(d,d->approve)==KL_LOGIN_SUCCESS);
        assert(!*d->portal.password && !*d->portal.account && !*form.password->value);
        assert(kl_login_phone_source(d) && !strcmp(kl_login_phone_source(d),name));
        if (reading_login) {
            resume_after_phone_login(KL_LOGIN_SUCCESS);
            puts("one-time phone input passed");
            return;
        }
        check_phone_search(&d,&screen,app.reader.chrome,name);
    }
    kl_login_close(&d);
    puts("one-time phone input passed");
}

static void assisted_reading(const char *name) {
    int direct=getenv("KL_TEST_READING_GENERIC")!=NULL;
    if (!direct) sample_account(name);
    for (int attempt=0;attempt<2;++attempt) {
        kl_login *d=login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,name,!direct);
        while (d->job.pid) {
            poll(NULL,0,10);
            assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
        }
        assert(d->signed_in==!direct && d->web_only==direct);
        if (!attempt) {
            assert(d->confirm && !kl_login_paint(d,&screen,app.reader.chrome));
            assert(!run_action(d,d->submit));
            if (direct) assert(d->phone==PHONE_LINK);
            else {
                assert(d->count==29);
                while (!d->fields[18].cell.h && d->page+1<d->pages) assert(!run_action(d,d->next));
                assert(!run_action(d,d->fields[18].cell) && d->phone==PHONE_WEB);
            }
            assert(strstr(d->host,"login.example.invalid:")==d->host);
            phone_reading_tests(d);
        }
        kl_login_close(&d);
    }
    puts("phone reading passed");
}

int login_from_shelf(kl_login *d) {
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->signed_in && d->confirm && !kl_login_completed(d,KL_LOGIN_CANCEL));
    assert(!kl_login_paint(d,&screen,app.reader.chrome) && !run_action(d,d->submit) && d->count==29);
    while (!d->fields[18].cell.h && d->page+1<d->pages) assert(!run_action(d,d->next));
    device_tests(d);
    assert(kl_login_completed(d,KL_LOGIN_CANCEL));
    return run_action(d,d->back);
}

static void sample(const char *name,int test_phone) {
    const char *window=getenv("KL_TEST_DEVICE_WINDOW");
    if (!window || !strcmp(window,"seed") || !strcmp(window,"reset")) sample_account(name);
    kl_login *d=login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,name,1);
    save_screen("signed-in.pgm");
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->signed_in && !kl_login_paint(d,&screen,app.reader.chrome));
    if (getenv("KL_TEST_PERSONAL_DEVICE")) {
        assert(d->confirm && !run_action(d,d->submit) && d->count==29);
        while (!d->fields[18].cell.h && d->page+1<d->pages)
            assert(!run_action(d,d->next));
        assert(!run_action(d,d->fields[18].cell));
        if (!d->phone) fprintf(stderr,"device authorization: %s\n",d->notice);
        assert(d->phone==PHONE_WEB && d->device_grant && d->authorize.w);
        assert(!d->device.w && !d->assist.w && !d->cookie.w && !d->companion.w);
        browser_confirm(d,"personal",0);
        if (!d->notice || !strstr(d->notice,"独立阅读")) fprintf(stderr,"grant: %s\n",d->notice);
        assert(d->signed_in && !d->unverified && !d->phone && strstr(d->notice,"独立阅读"));
        save_screen("device-authorized.pgm");
        kl_login_close(&d);
        puts("independent site authorization passed");
        return;
    }
    if (test_phone) phone_tests(d);
    else if (getenv("KL_TEST_ENGINE_SAMPLE")) {
        assert(d->confirm && !run_action(d,d->submit) && d->count==29);
        while (!d->fields[18].cell.h && d->page+1<d->pages)
            assert(!run_action(d,d->next));
        device_tests(d);
        if (getenv("KL_TEST_ASSIST_OFFLINE")) {
            assert(d->phone==PHONE_WEB && run_action(d,d->back)==KL_LOGIN_CANCEL);
            kl_login_close(&d);
            d=kl_login_open(app.program,app.worker_state,name,"书源登录");
            assert(d);
            while (d->job.pid) {
                poll(NULL,0,10);
                assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
            }
            assert(d->signed_in && !kl_login_paint(d,&screen,app.reader.chrome));
        }
    }
    if (window && strcmp(window,"signout") && strcmp(window,"reset")) {
        assert(d->signed_in);
        kl_login_close(&d);
        puts("window closed without logout");
        return;
    }
    assert(run_action(d,d->logout)==KL_LOGIN_LOGOUT);
    kl_login_close(&d);
    puts("form pagination, masked input, login, new worker and logout passed");
}
static void web_authorization(const char *name,const char *expect) {
    kl_login *d=kl_login_open(app.program,app.worker_state,name,"书源网页授权");
    assert(d);
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->confirm && d->direct_web && !kl_login_paint(d,&screen,app.reader.chrome));
    int prior=d->signed_in;
    save_screen("web-entry.pgm");
    int result=run_action(d,d->submit);
    const char *hosts[]={"identity.example.invalid:", "consent.example.invalid:"};
    for (int i=0;i<2 && d->web;++i) {
        assert(!result && d->job.pid && !strncmp(d->host,hosts[i],strlen(hosts[i])));
        assert(d->web->count>=1 && is(d->web->items,"submit"));
        save_screen(i?"web-consent.pgm":"web-sign-in.pgm");
        if (!strcmp(expect,"cancel")) {
            assert(run_action(d,d->back)==KL_LOGIN_CANCEL);
            kl_login_close(&d);
            puts("authorization cancelled");
            return;
        }
        result=run_action(d,d->web->items[0].cell);
    }
    assert(!d->web);
    if (!strcmp(expect,"success")) assert(result==KL_LOGIN_SUCCESS && d->signed_in);
    else assert(!result && d->unverified && prior==d->signed_in);
    kl_login_close(&d);
    puts("verified authorization outcome");
}

static void steps(const char *name) {
    kl_login *d=kl_login_open(app.program,app.worker_state,name,"多步登录");
    assert(d);
    while (d->job.pid) {
        poll(NULL,0,10);
        assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
    }
    assert(d->confirm && !d->signed_in && !kl_login_paint(d,&screen,app.reader.chrome));
    assert(!run_action(d,d->submit));
    pid_t pid=d->job.pid;
    const char *screens[]={"step1.pgm","step2.pgm","retry.pgm"};
    const char *answers[]={"demo","0000","3569"};
    for (int step=0;step<3;++step) {
        assert(pid && d->job.pid==pid && waiting_form(d) && kl_login_wait(d)>=1000);
        assert(d->count==2 && !d->page && d->retry==(step==2));
        assert(is(&d->fields[0],"text") && !*d->fields[0].value);
        assert(!strcmp(d->fields[0].name,step?"验证码":"账号"));
        assert(is(&d->fields[1],"button") && !strcmp(d->fields[1].name,step?"登录":"下一步"));
        save_screen(screens[step]);
        assert(!run_action(d,d->fields[0].cell) && d->edit==0);
        assert(d->entry.mode==(step?KL_CORE_TEXT_NUMBER:KL_CORE_TEXT_ENGLISH));
        assert(!run_action(d,submit_key(d,answers[step])));
        assert(!strcmp(d->fields[0].value,answers[step]));
        assert(run_action(d,d->fields[1].cell)==(step==2?KL_LOGIN_SUCCESS:KL_LOGIN_WAIT));
    }
    assert(!d->job.pid && d->signed_in && !d->fields && !d->bytes);
    kl_login_close(&d);
    for (int timeout=0;timeout<2;++timeout) {
        d=kl_login_open(app.program,app.worker_state,name,"多步登录");
        assert(d);
        while (d->job.pid) {
            poll(NULL,0,10);
            assert(!kl_login_event(d,screen.xres,screen.yres,NULL));
        }
        assert(d->signed_in && !kl_login_paint(d,&screen,app.reader.chrome));
        assert(!run_action(d,d->submit) && waiting_form(d));
        if (timeout) {
            d->deadline=seconds();
            assert(kl_login_event(d,screen.xres,screen.yres,NULL)==KL_LOGIN_CANCEL);
        } else assert(run_action(d,d->back)==KL_LOGIN_CANCEL);
        kl_login_close(&d);
    }
    puts("interactive multi-step login, retry, worker continuity, back and timeout passed");
}
static void personal_resume_test(void) {
    char json[] = "{\"ok\":true,\"result\":[{\"url\":\"one\"},"
                  "{\"url\":\"two\",\"deviceResume\":true},{\"url\":\"three\"}]}";
    kl_worker response = {.reply=json, .length=strlen(json)};
    kl_book book = {.source="fiction", .toc_url="toc"};
    assert(!kl_book_take_toc(&book, &response));
    kl_position position = {.px=40};
    char path[] = "progress-XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    assert(kl_book_position(&book, path, &position) == SIZE_MAX);
    assert(dprintf(fd, "{\"version\":1,\"source\":\"fiction\",\"toc\":\"toc\","
                       "\"chapter\":\"two\",\"document\":\"0123456789abcdef\",\"offset\":42}") > 0);
    close(fd);
    assert(kl_book_position(&book, path, &position) == 1 && position.anchor == 42);
    book.device_resume = 1;
    assert(kl_book_position(&book, path, &position) == 1 && position.anchor == 42);
    book.device_resume = 3;
    assert(kl_book_position(&book, path, &position) == 2 && !position.anchor && !position.chapter[0]);
    assert(!unlink(path));
    assert(kl_book_position(&book, path, &position) == 2);
    kl_book_close(&book);
    puts("Personal chapter resume and local offset protection passed");
}
int main(int argc,char **argv) {
    assert(argc>=9 && argc<=11);
    assert(!strcmp(kl_source_caption("⭕账号登录","操作"),"账号登录"));
    assert(!strcmp(kl_source_caption("☁️前往社区","操作"),"前往社区"));
    assert(!strcmp(kl_source_caption("👩‍💻  登录","操作"),"登录"));
    assert(!strcmp(kl_source_caption("常见问题？","操作"),"常见问题？"));
    assert(valid_cookie_pair("_.-9Z=abcd=="));
    const char *bad[]={"", "key=", "=value", "key=a;b", "a=b,c", "a=b\"c", "a=b\\c",
                       "a=two words", "a=非ASCII", "a?=1", "Password=x", "PASSWD=x", "pwd=x"};
    for (size_t i=0; i<sizeof(bad)/sizeof(*bad); ++i) assert(!valid_cookie_pair(bad[i]));
    char boundary[514];
    memset(boundary,'a',sizeof(boundary));
    boundary[64]='=';
    boundary[512]=0;
    assert(valid_cookie_pair(boundary));
    boundary[512]='a';
    boundary[513]=0;
    assert(!valid_cookie_pair(boundary));
    boundary[64]='a';
    boundary[512]=0;
    boundary[65]='=';
    assert(!valid_cookie_pair(boundary));
    app.menu_font=app.font=argv[1];
    app.program=argv[2];
    app.worker_state=argv[3];
    app.position="position.json";
    int w=atoi(argv[4]),h=atoi(argv[5]);
    app.ppi=atoi(argv[6]);
    screen=(kl_core_eink){.xres=w,.yres=h,.line_length=w,.page_count=1,.render_buffer=calloc(w,h)};
    app.reader.chrome=kl_core_font_open(app.menu_font,32);
    assert(screen.render_buffer && app.reader.chrome);
    if (getenv("KL_TEST_WIFI_IMPORT") || getenv("KL_TEST_RESOURCES")) {
        if (getenv("KL_TEST_WIFI_IMPORT")) wifi_library_ui(&screen,app.reader.chrome,app.program,app.worker_state,argv[7]);
        else resource_library_ui(&screen,app.reader.chrome,app.program,app.worker_state,argv[7]);
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_WEB_AUTH")) {
        web_authorization(argv[7],getenv("KL_TEST_WEB_AUTH"));
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_LOGIN_STEPS")) {
        steps(argv[7]);
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_RESTORE_SEARCH")) {
        assert(!login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,argv[7],0));
        kl_core_font_close(app.reader.chrome);
        puts("search scope checked");
        return 0;
    }
    if (getenv("KL_TEST_PERSONAL_SHELF")) {
        if (getenv("KL_TEST_DEVICE_LOGIN")) sample_account(argv[7]);
        assert(!login_from_library(&screen,app.reader.chrome,app.program,app.worker_state,argv[7],1));
        save_screen("personal-shelf.pgm");
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_ASSIST_LAYOUT")) {
        assist_layout();
        reader_login_layout();
        personal_shelf_layout(&screen,app.reader.chrome);
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_DEVICE_LOGIN") || getenv("KL_TEST_DEVICE_ENGINE")) {
        web_boundaries();
        canvas_boundaries();
        browser_boundaries();
    }
    if (getenv("KL_TEST_ENGINE_GENERIC")) {
        generic_engine(argv[7]);
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_PHONE_INPUT")) {
        phone_input_test(argv[7]);
        if (!getenv("KL_TEST_READ_LOGIN")) kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (getenv("KL_TEST_PERSONAL_DEVICE")) {
        personal_shelf_layout(&screen,app.reader.chrome);
        personal_resume_test();
    }
    if (getenv("KL_TEST_READING")) assisted_reading(argv[7]);
    else sample(argv[7],argc==11);
    if (getenv("KL_TEST_ENGINE_SAMPLE") || getenv("KL_TEST_READING") || getenv("KL_TEST_PERSONAL_DEVICE")) {
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        return 0;
    }
    if (argc==11) web_code(argv[10]);
    if (getenv("KL_TEST_PORTAL")) {
        web_poll(argv[8]);
        kl_core_font_close(app.reader.chrome);
        free(screen.render_buffer);
        puts("browser handoff passed");
        return 0;
    }
    if (argc>=10) steps(argv[9]);
    kl_core_font_close(app.reader.chrome);
    app.reader.chrome=NULL;
    static kl_book book;
    app.book=&book;
    assert(!kl_book_open(&book,argv[8]));
    assert(!open_reading(&app,NULL,0,w,h));
    kl_settings_menu settings={0};
    app.settings=&settings;
    app.next_status_check=UINT64_MAX;
    assert(!read_pages_loop(&app,&screen,&(kl_core_input){0},-1,1,&(kl_power){0}));
    assert(stage==5 && !app.login);
    puts("401, image verification and automatic resume passed");
    close_reading(&app);
    free(screen.render_buffer);
    return 0;
}
