#define _DEFAULT_SOURCE
#define _POSIX_C_SOURCE 200809L
#include "source_login.h"
#include "menu_controls.h"
#include "phone_reading.h"
#include "ui/text_keyboard.h"
#include "protocol/json_util.h"
#include "vendor/stb_image.h"
#include "vendor/qrcodegen.h"
#include <arpa/inet.h>
#include "settings/wifi_address.h"
#include <poll.h>
#include <signal.h>
#ifndef portal_wifi
#define portal_wifi wifi_ip
#endif
#include <errno.h>
#include <linux/input.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { MAX_FIELDS = 96, MAX_PROMPT = 192 * 1024, MAX_PHONE = 1536, COOKIE_LIMIT = 512,
       MAX_WEB_ITEMS = 16, MAX_WEB_PROMPT = 16 * 1024, MAX_WEB_IMAGE = 64 * 1024,
       WEB_WIDTH = 600, WEB_HEIGHT = 720, WEB_SNAPSHOT = 8 + WEB_WIDTH * WEB_HEIGHT };
enum frame_type { PICTURE, FORM, SUBMISSION, PHONE, WEB_FORM };
enum phone_mode { PHONE_NONE, PHONE_SCAN, PHONE_WEB, PHONE_CODE, PHONE_LINK, PHONE_COOKIE, PHONE_DEVICE };
enum assist_state { ASSIST_NONE, ASSIST_OFFLINE, ASSIST_CONFIRM, ASSIST_ACTIVE };
typedef kl_core_ui_box box;
typedef struct {
    char name[192], type[20], value[1025];
    char options[24][97];
    int choices, trigger, account_login;
    box cell;
} field;

typedef struct { int min, step, intervals; } web_range;

/* A canvas has exactly one local callback in flight. Coalesce unsent
   motion, but preserve the final release/cancel separately. */
typedef struct {
    int active, dirty, moved, value;
    int adjusting, input_queued; /* Stepper owns input until its latest frame is visible. */
    const char *end;
    int64_t reply_until;
} web_canvas;

/* Website values have a separate lifetime and never enter the source's form. */
typedef struct {
    char title[97];
    field items[MAX_WEB_ITEMS];
    web_range ranges[MAX_WEB_ITEMS];
    int drag, original; /* 1-based index of the captured slider, zero when idle. */
    int64_t preview_at;
    int count, page, pages;
    box prev, next;
    unsigned char *pixels, *overlay; /* Gray background and optional gray/alpha strip. */
    int iw, ih, ow, grab; /* grab is the 1-based horizontal contact inside the strip. */
    web_canvas canvas;
    box image;
    int point, selected, px, py; /* Original image pixels, never screen coordinates. */
} web_form;

/* A KLB1 request owns one reply. A zero poll_at means we are between
   requests, so keep the previous page visible but never send a second reply. */
typedef struct {
    unsigned char *snapshot;
    int64_t poll_at;
    int loading, polling, deferred, tap_x, tap_y, interacted;
    box viewport, buttons[4];
} web_browser;

typedef struct {
    kl_worker job;
    int active, receipt, reading, connected;
    int input, review, login;
    char account[1025], password[1025];
    phone_chapter chapter;
    char *selection;
    char titles[8][193];
    char suffixes[8][6];
    const char *results[8];
    int selected, completed, updated, kept, reviewing, importing, first, limit;
    box more;
    char pairing[112];
    time_t started, checked;
    const char *error;
    char ip[INET_ADDRSTRLEN], mask[INET_ADDRSTRLEN], address[48], pin[9];
    uint8_t qr[qrcodegen_BUFFER_LEN_MAX];
} browser_portal;

struct kl_login {
    const char *program, *state, *notice;
    char source[256], title[256], revision[65], layout[33];
    char approved_revision[65];
    field *fields;
    web_form *web;
    web_browser browser;
    int count, page, pages, edit, redraw, signed_in, confirm, touched, x, y;
    /* The one-shot phone connection can end before the source's login job. */
    enum { INPUT_NONE, INPUT_SUBMITTED, INPUT_VERIFIED } phone_form;
    int opening, retry, web_only, direct_web, unverified, device_grant, site_confirmed;
    enum frame_type frame;
    enum phone_mode phone, submitted_phone;
    enum assist_state assist_state;
    ino_t assist_socket;
    browser_portal portal;
    box authorize, companion, phone_input, approve;
    char target[1025];
    char host[49];
    uint8_t qr[qrcodegen_BUFFER_LEN_MAX];
    kl_core_text_input entry;
    kl_worker job, *reader;
    time_t deadline;
    unsigned char *bytes, *image;
    int iw, ih;
    size_t expected, received;
    box back, logout, prev, next, submit, cookie, device, assist, assist_action;
    const char *cookie_error;
};

static int64_t login_ms(void) {
    struct timespec t;
    return clock_gettime(CLOCK_MONOTONIC,&t) ? 0 : (int64_t)t.tv_sec*1000+t.tv_nsec/1000000;
}

static time_t seconds(void) { return login_ms()/1000; }

static void erase(void *p, size_t n) {
    volatile unsigned char *bytes = p;
    while (n--) *bytes++ = 0;
}

/* The browser receives a copy of the public challenge only. The existing
   interactive job is the sole owner of the transaction and its response. */
static void close_portal(kl_login *d) {
    browser_portal *p=&d->portal;
    if (p->job.pid) {
        if (p->receipt) shutdown(fileno(p->job.sidecar),SHUT_WR);
        // Let the worker remove its temporary firewall rule before reaping.
        kill(p->job.pid,SIGTERM);
        for (int i=0;i<50 && !kl_worker_poll(&p->job);++i) poll(NULL,0,10);
    }
    if (p->job.reply) erase(p->job.reply,p->job.capacity);
    kl_worker_close(&p->job);
    phone_chapter_clear(&p->chapter);
    free(p->selection);
    erase(p,sizeof(*p));
    d->redraw=1;
}

static void open_input(kl_login *d) {
    browser_portal *p=&d->portal;
    p->input=p->active=1;
    p->error="无法开启手机登录，请返回重试";
    if (portal_wifi(p->ip,p->mask)) {
        p->error="请先连接 Wi-Fi，再返回重试";
        return;
    }
    char source[sizeof(d->title)*6+3], request[sizeof(source)+180];
    if (kl_core_json_quote(kl_source_caption(d->title,"书源登录"),source,sizeof(source))<0) return;
    int n=snprintf(request,sizeof(request),
        "{\"op\":\"phone_input\",\"address\":\"%s\",\"netmask\":\"%s\",\"source\":%s,\"revision\":\"%.8s\"}",
        p->ip,p->mask,source,d->revision);
    /* Never let a paired phone replace an existing account without local review. */
    p->job.interactive=!d->signed_in;
    if (n>0 && (size_t)n<sizeof(request) && !kl_worker_start(&p->job,d->program,d->state,request,n)) {
        p->error=NULL;
        p->started=seconds();
    }
}

static void open_portal(kl_login *d,int reading) {
    browser_portal *p=&d->portal;
    p->active=1;
    p->reading=reading;
    p->error=reading?"无法开启伴读，请返回重试":"无法开启授权，请返回重试";
    if (portal_wifi(p->ip,p->mask)) {
        p->error="请先连接 Wi-Fi，再返回重试";
        return;
    }
    int size=d->phone==PHONE_SCAN?qrcodegen_getSize(d->qr):0;
    size_t cap=sizeof(d->target)*6+256+size*size;
    char *data=malloc(cap);
    if (!data) return;
    int n=snprintf(data,cap,"{\"op\":\"authorize_browser\",\"address\":\"%s\",\"netmask\":\"%s\",\"mode\":\"%s\",\"url\":",
                   p->ip,p->mask,reading?"reading":size?"scan":d->phone==PHONE_CODE?"code":"web");
    if (n>0 && (size_t)n<cap && kl_core_json_quote(d->target,data+n,cap-n)>=0) {
        n+=strlen(data+n);
        if (size) {
            n+=snprintf(data+n,cap-n,",\"qr\":\"");
            for (int y=0;y<size;++y) for (int x=0;x<size;++x)
                data[n++]=qrcodegen_getModule(d->qr,x,y)?'1':'0';
            data[n++]='"';
        }
        data[n++]='}';
        p->job.interactive=!reading && d->phone!=PHONE_CODE;
        if (!kl_worker_start(&p->job,d->program,d->state,data,n)) {
            p->error=NULL;
            p->started=seconds();
        }
    }
    erase(data,cap);
    free(data);
}

static int portal_address(browser_portal *p,const char *json,size_t len) {
    char expected[32];
    snprintf(expected,sizeof(expected),"http://%s:",p->ip);
    if (kl_core_json_str(json,len,"address",p->address,sizeof(p->address)) ||
        strncmp(p->address,expected,strlen(expected))) return 0;
    const char *port=p->address+strlen(expected);
    return *port && strlen(port)<=5 && strspn(port,"0123456789")==strlen(port) && atoi(port)>0 && atoi(port)<=65535;
}

static int portal_ready(browser_portal *p, size_t len) {
    char link[80];
    if (!portal_address(p,p->job.reply,len) ||
        kl_core_json_str(p->job.reply,len,"code",p->pin,sizeof(p->pin)) ||
        strlen(p->pin)!=8 || strspn(p->pin,"0123456789")!=8) return 0;
    snprintf(link,sizeof(link),"%s/#%s",p->address,p->pin);
    uint8_t work[qrcodegen_BUFFER_LEN_MAX];
    int ok=qrcodegen_encodeText(link,work,p->qr,qrcodegen_Ecc_MEDIUM,
                                qrcodegen_VERSION_MIN,qrcodegen_VERSION_MAX,qrcodegen_Mask_AUTO,true);
    erase(link,sizeof(link));
    erase(work,sizeof(work));
    return ok;
}

static void free_web_form(web_form *web) {
    if (web->pixels) {
        erase(web->pixels,web->iw*web->ih);
        if (web->canvas.active) free(web->pixels);
        else stbi_image_free(web->pixels);
    }
    if (web->overlay) {
        erase(web->overlay,2*web->ow*web->ih);
        stbi_image_free(web->overlay);
    }
    erase(web,sizeof(*web));
    free(web);
}

static void clear_web(kl_login *d) {
    d->assist_action=(box){0};
    if (d->browser.snapshot) {
        erase(d->browser.snapshot,WEB_SNAPSHOT);
        free(d->browser.snapshot);
        d->browser=(web_browser){0};
        d->edit=-1;
        erase(&d->entry,sizeof(d->entry));
    }
    if (!d->web) return;
    free_web_form(d->web);
    d->web=NULL;
    d->edit=-1;
    erase(&d->entry,sizeof(d->entry));
}

static void clear_form(kl_login *d) {
    if (d->fields) erase(d->fields, sizeof(field) * MAX_FIELDS);
    free(d->fields);
    d->fields = NULL;
    d->count = d->page = d->pages = d->retry = 0;
    d->prev = d->next = (box){0};
    d->edit = -1;
    erase(&d->entry,sizeof(d->entry));
    erase(d->layout,sizeof(d->layout));
    erase(d->revision,sizeof(d->revision));
}

static void clear_frame(kl_login *d) {
    if (d->bytes) erase(d->bytes,d->expected);
    free(d->bytes);
    d->bytes = NULL;
    d->expected = d->received = 0;
    d->frame = PICTURE;
}

void kl_login_close(kl_login **owner) {
    kl_login *d = *owner;
    if (!d) return;
    close_portal(d);
    kl_worker_close(&d->job);
    clear_web(d);
    clear_form(d);
    clear_frame(d);
    stbi_image_free(d->image);
    erase(d, sizeof(*d));
    free(d);
    *owner = NULL;
}

static int is(const field *f, const char *type) { return !strcmp(f->type, type); }

/* Only a single, unambiguous local login action and a conventional account
   and password pair. No token, custom input, web prompt or multi-step form. */
typedef struct { field *account, *password; int button; } account_form;

static int account_fields(kl_login *d,account_form *out) {
    if (d->job.pid || d->reader || !d->fields || d->edit>=0 || d->phone ||
        d->web || d->opening || strlen(d->revision)!=64 ||
        strspn(d->revision,"0123456789abcdef")!=64) return 0;
    account_form form={NULL,NULL,-1};
    int actions=0;
    for (int i=0;i<d->count;++i) {
        field *f=&d->fields[i];
        const char *name=kl_source_caption(f->name,"");
        if (is(f,"label")) continue;
        if (is(f,"button")) {
            actions=1;
            if (!f->account_login) continue;
            if (form.button>=0) return 0;
            form.button=i;
        } else if (actions) {
            // Aggregators may append independent site logins below the
            // first group of buttons. Never fill or submit those fields.
            if (!form.account || !form.password || form.button<0 ||
                !strcmp(f->name,form.account->name) || !strcmp(f->name,form.password->name)) return 0;
        } else if (is(f,"text") && !form.account &&
                   (!strcmp(name,"邮箱") || !strcmp(name,"账号") || !strcmp(name,"帐号") ||
                    !strcmp(name,"用户名") || !strcmp(name,"手机号") || !strcmp(name,"手机号码") ||
                    !strcasecmp(name,"username") || !strcasecmp(name,"account") ||
                    !strcasecmp(name,"email") || !strcasecmp(name,"phone"))) form.account=f;
        else if (is(f,"password") && !form.password &&
                 (!strcmp(name,"密码") || !strcmp(name,"口令") || !strcasecmp(name,"password"))) form.password=f;
        else return 0;
    }
    if (!form.account || !form.password || form.button<0) return 0;
    if (out) *out=form;
    return 1;
}

static void queue_packet(kl_login *d, unsigned char *packet, size_t length) {
    uint32_t header=htonl((uint32_t)length);
    memcpy(packet,&header,4);
    d->bytes=packet;
    d->frame=SUBMISSION;
    d->expected=length+4;
    d->received=0;
}

static int start_request(kl_login *d, const char *action, int index, const account_form *input) {
    char source[sizeof(d->source) * 6 + 3];
    if (kl_core_json_quote(d->source, source, sizeof(source)) < 0) return -1;
    size_t cap = 2400 + (index >= 0 ? (size_t)d->count * 7400 : 0);
    unsigned char *packet = malloc(cap+4);
    if (!packet) return -1;
    char *request = (char *)packet+4;
    int n = snprintf(request, cap, "{\"op\":\"source_login\",\"source\":%s,\"action\":\"%s\"", source, action);
    int status = -1;
    if (n < 0 || (size_t)n >= cap) goto finish;
    if (d->direct_web && !strcmp(action,"open")) {
        if (strlen(d->approved_revision)!=64 || strspn(d->approved_revision,"0123456789abcdef")!=64) goto finish;
        n += snprintf(request+n,cap-n,",\"revision\":\"%s\"",d->approved_revision);
        if ((size_t)n+2>=cap) goto finish;
    }
    if (index >= 0) {
        memcpy(d->approved_revision,d->revision,sizeof(d->revision));
        n += snprintf(request+n, cap-n, ",\"revision\":\"%s\",\"layout\":\"%s\",\"index\":%d,\"form\":{",
                      d->revision, d->layout, index);
        int count = 0;
        for (int i=0; i<d->count; ++i) {
            field *f = d->fields+i;
            if (is(f,"button") || is(f,"label")) continue;
            const char *value=f->value;
            if (input) {
                if (f==input->account) value=d->portal.account;
                else if (f==input->password) value=d->portal.password;
                else continue;
            }
            if (count++) request[n++] = ',';
            int len = kl_core_json_quote(f->name, request+n, cap-n);
            if (len < 0) goto finish;
            n += (int)strlen(request+n);
            request[n++] = ':';
            len = kl_core_json_quote(value, request+n, cap-n);
            if (len < 0) goto finish;
            n += (int)strlen(request+n);
        }
        request[n++] = '}';
    }
    request[n++] = '}';
    if (d->opening && index >= 0) {
        if (n > MAX_PROMPT || d->bytes || !d->job.pid) goto finish;
        queue_packet(d,packet,(size_t)n);
        packet = NULL;
        clear_form(d);
        status = 0;
    } else {
        d->job.interactive = 1;
        status = kl_worker_start(&d->job, d->program, d->state, request, (size_t)n);
        d->opening = !status && !strcmp(action,"open");
    }
    d->deadline = seconds()+30;
    d->submitted_phone=d->direct_web && d->opening ? PHONE_DEVICE : PHONE_NONE;
    if (d->submitted_phone==PHONE_DEVICE) d->deadline=seconds()+180;
    d->phone_form = !status && input ? INPUT_SUBMITTED : INPUT_NONE;
    d->device_grant=0;
    d->site_confirmed=0;
    d->unverified=0;
    d->notice = index < 0 ? "正在读取书源…" : "正在提交…";
finish:
    if (packet) erase(packet,cap+4);
    free(packet);
    return status;
}

static int start(kl_login *d, const char *action, int index) {
    return start_request(d,action,index,NULL);
}

kl_login *kl_login_open(const char *program, const char *state, const char *source, const char *title) {
    kl_login *d = calloc(1,sizeof(*d));
    if (!d || !source || strlen(source) >= sizeof(d->source)) { free(d); return NULL; }
    d->program = program;
    d->state = state;
    d->edit = -1;
    d->redraw = 1;
    strcpy(d->source,source);
    snprintf(d->title,sizeof(d->title),"%s",title && *title ? title : "书源登录");
    if (start(d,"status",-1)) d->notice = "暂时无法读取书源";
    return d;
}

int kl_login_completed(const kl_login *d, int action) {
    /* A verified web grant stays on screen until the user goes back.
       A pre-existing session or simply opening the website is insufficient. */
    return action == KL_LOGIN_SUCCESS ||
           (action == KL_LOGIN_CANCEL && d && d->site_confirmed &&
            d->signed_in && !d->unverified && !d->job.pid);
}

const char *kl_login_phone_source(const kl_login *d) {
    return d && d->phone_form == INPUT_VERIFIED ? d->source : NULL;
}

static int option(const char *s, size_t n, void *owner) {
    field *f = owner;
    if (f->choices >= 24) return -1;
    return kl_core_json_string_value(s,n,f->options[f->choices++],sizeof(f->options[0]));
}
static int add(const char *s, size_t n, void *owner) {
    kl_login *d = owner;
    if (d->count >= MAX_FIELDS) return -1;
    field *f = d->fields + d->count++;
    (void)kl_core_json_bool(s,n,"trigger",&f->trigger);
    (void)kl_core_json_bool(s,n,"accountLogin",&f->account_login);
    return kl_core_json_str(s,n,"name",f->name,sizeof(f->name)) ||
           kl_core_json_str(s,n,"type",f->type,sizeof(f->type)) ||
           kl_core_json_str(s,n,"value",f->value,sizeof(f->value)) ||
           kl_core_json_array_view(s,n,"options",option,f);
}

/* Only the fresh result of the current action may produce a positive
   receipt. A prior signed-in account is deliberately insufficient. */
static void portal_receipt(kl_login *d,const char *outcome) {
    browser_portal *p=&d->portal;
    if (!p->receipt) return;
    char result=((!p->login && !strcmp(outcome,"authorized")) ||
                (!strcmp(outcome,"success") && d->signed_in)) ? 'Y' :
                p->login && !strcmp(outcome,"continueOnKindle") ? 'C' :
                p->login && !*outcome ? '?' :
                !strcmp(outcome,"siteSessionRequired") ? 'P' : 'N';
    send(fileno(p->job.sidecar),&result,1,MSG_NOSIGNAL|MSG_DONTWAIT);
    close_portal(d);
}

static int reply(kl_login *d, const char *s, size_t n) {
    char outcome[24], kind[24] = "", status[16];
    d->notice = "未能完成操作，请检查书源和网络";
    if (!s || kl_core_json_str(s,n,"result.outcome",outcome,sizeof(outcome)) ||
        kl_core_json_str(s,n,"result.status",status,sizeof(status))) {
        d->phone_form=INPUT_NONE;
        portal_receipt(d,"");
        return KL_LOGIN_WAIT;
    }
    char name[sizeof(d->title)];
    if (!kl_core_json_str(s,n,"result.sourceName",name,sizeof(name)) && *name)
        strcpy(d->title,name);
    d->signed_in = !strcmp(status,"signedIn");
    d->site_confirmed = !strcmp(outcome,"authorized");
    d->phone_form = d->phone_form == INPUT_SUBMITTED && d->signed_in &&
                    (!strcmp(outcome,"success") || d->site_confirmed) ? INPUT_VERIFIED : INPUT_NONE;
    portal_receipt(d,outcome);
    if (!strcmp(outcome,"success") && d->signed_in) return KL_LOGIN_SUCCESS;
    if (!strcmp(outcome,"logout")) return KL_LOGIN_LOGOUT;
    if (!strcmp(outcome,"close")) return KL_LOGIN_CANCEL;
    if (!strcmp(outcome,"info")) {
        kl_core_json_str(s,n,"result.kind",kind,sizeof(kind));
        d->web_only = !strcmp(kind,"loginWeb");
        int configured=0;
        d->direct_web=d->web_only && !kl_core_json_bool(s,n,"result.webAuth",&configured) && configured;
        if (d->web_only && kl_core_json_str(s,n,"result.revision",d->approved_revision,sizeof(d->approved_revision)))
            d->approved_revision[0]=0;
        d->confirm = d->web_only || !strcmp(kind,"loginForm");
        d->notice = d->direct_web ? "登录状态仅保存在本机" :
                    d->web_only ? "手机浏览器的登录状态不会同步到本机" :
                    d->confirm ? "仅向信任的书源提交账号信息" :
                    "该书源未提供可用的登录表单";
    } else if (!strcmp(outcome,"form")) {
        clear_form(d);
        d->fields = calloc(MAX_FIELDS,sizeof(field));
        if (!d->fields || kl_core_json_str(s,n,"result.revision",d->revision,sizeof(d->revision)) ||
            kl_core_json_str(s,n,"result.layout",d->layout,sizeof(d->layout)) ||
            kl_core_json_array_view(s,n,"result.items",add,d) || !d->count) {
            clear_form(d);
            d->notice = "无法解析该登录表单";
        } else {
            (void)kl_core_json_bool(s,n,"result.retry",&d->retry);
            d->notice = d->retry ? "输入有误，请重新填写" : "登录状态仅保存在本机";
        }
    } else if (!strcmp(outcome,"browser")) d->notice = "暂不支持此网页的交互方式";
    else if (!strcmp(outcome,"authorized"))
        d->notice = d->device_grant ? "已授权，Kindle 可独立阅读" : "授权已保存";
    else if (!strcmp(outcome,"opened")) d->notice = "仅在手机打开，未同步登录状态";
    else if (!strcmp(outcome,"deviceUnsupported")) {
        d->unverified=1;
        d->notice="本机不支持此登录页，原登录状态未变";
    } else if (!strcmp(outcome,"deviceLowMemory")) {
        d->unverified=1;
        d->notice="内存不足，请稍后重试，登录状态未变";
    } else if (!strcmp(outcome,"assistUnavailable")) {
        d->unverified=1;
        d->notice="电脑连接已断开，原登录状态已保留";
    } else if (!strcmp(outcome,"deviceGrantPending")) {
        d->unverified=1;
        d->notice="手机尚未确认，请重新扫码授权";
    } else if (!strcmp(outcome,"deviceGrantDenied")) {
        d->unverified=1;
        d->notice="授权被拒绝，原登录状态未变";
    } else if (!strcmp(outcome,"deviceGrantExpired")) {
        d->unverified=1;
        d->notice="授权码已过期，请重新扫码";
    } else if (!strcmp(outcome,"deviceGrantUnavailable")) {
        d->unverified=1;
        d->notice="网站暂时无法授权，请稍后重试";
    } else if (!strcmp(outcome,"siteSessionRequired")) {
        d->unverified=1;
        d->notice="此站需要 Cookie，手机登录仅在手机生效";
    } else if (!strcmp(outcome,"invalidAuth") || !strcmp(outcome,"webAuthFailed") || !strcmp(outcome,"webUnsupported")) {
        d->unverified=1;
        d->notice = !strcmp(outcome,"invalidAuth") ? "书源授权配置无效，请检查或更新书源" :
                    !strcmp(outcome,"webUnsupported") ? "当前授权页需要浏览器支持" : "授权未通过，原登录状态未变";
    } else if (!strcmp(outcome,"unverified")) {
        d->unverified=1;
        d->notice = d->device_grant ? "未能验证设备授权，原登录状态未变" :
                    d->submitted_phone==PHONE_COOKIE ? "Cookie 验证未通过，原有登录状态已保留" :
                    d->submitted_phone==PHONE_DEVICE ? "网站未确认登录，原登录状态未变" :
                    d->submitted_phone==PHONE_WEB ? "网站未授权，浏览器登录仅在浏览器生效" :
                    d->submitted_phone==PHONE_SCAN ? "未获得授权，请重新扫码" : "未获得授权，请重试";
    } else if (!strcmp(outcome,"updated")) d->notice = "书源设置已保存";
    else if (!strcmp(outcome,"unchanged")) d->notice = "登录状态未改变，请核对输入";
    else if (!strcmp(outcome,"rejected")) d->notice = "书源未接受提交，请核对输入";
    return KL_LOGIN_WAIT;
}

// Bits 31 and 30 tag source forms, phone prompts and website forms.
static int channel(kl_worker *job) {
    return job->interactive && job->sidecar ? fileno(job->sidecar) : -1;
}
static int waiting_form(const kl_login *d) {
    return d->opening && d->count > 0;
}
static int transient(void) {
    return errno==EINTR || errno==EAGAIN || errno==EWOULDBLOCK;
}

static int receive_phone(kl_login *d) {
    const char *data=(const char *)d->bytes;
    char mode[8], url[1025];
    if (kl_core_json_str(data,d->expected,"mode",mode,sizeof(mode)) ||
        kl_core_json_str(data,d->expected,"host",d->host,sizeof(d->host))) return -1;
    enum phone_mode phone = !strcmp(mode,"scan") ? PHONE_SCAN : !strcmp(mode,"web") ? PHONE_WEB :
                            !strcmp(mode,"code") ? PHONE_CODE : !strcmp(mode,"link") ? PHONE_LINK : PHONE_NONE;
    int grant=0;
    if (kl_core_json_has(data,d->expected,"deviceGrant") &&
        (kl_core_json_bool(data,d->expected,"deviceGrant",&grant) || (grant && phone!=PHONE_WEB)))
        return -1;
    // The worker parses the URL. Check the displayed authority against the
    // actual QR payload too, without decoding or rewriting its signed query.
    if (!phone || !d->host[0] || strspn(d->host,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.:-[]") != strlen(d->host))
        return -1;
    uint8_t work[qrcodegen_BUFFER_LEN_MAX];
    int ok = !kl_core_json_str(data,d->expected,"url",url,sizeof(url)) &&
             !strncmp(url,"https://",8) && strcspn(url+8,"/?#")==strlen(d->host) &&
             !memcmp(url+8,d->host,strlen(d->host)) &&
             qrcodegen_encodeText(url,work,d->qr,qrcodegen_Ecc_MEDIUM,
                                  qrcodegen_VERSION_MIN,qrcodegen_VERSION_MAX,qrcodegen_Mask_AUTO,true);
    erase(work,sizeof(work));
    if (ok) strcpy(d->target,url);
    erase(url,sizeof(url));
    if (!ok) return -1;
    d->phone=phone;
    d->device_grant=grant;
    d->deadline=seconds()+175;
    d->redraw=1;
    return 1;
}

static int web_action(const field *f) {
    return is(f,"submit") || is(f,"link") || is(f,"image");
}

static int add_web(const char *s,size_t n,void *owner) {
    web_form *web=owner;
    if (web->count>=MAX_WEB_ITEMS) return -1;
    field *f=web->items+web->count++;
    if (kl_core_json_str(s,n,"name",f->name,73) || !*f->name ||
        kl_core_json_str(s,n,"type",f->type,sizeof(f->type))) return -1;
    if (is(f,"range")) {
        long min,max,step,value;
        if (kl_core_json_int(s,n,"min",&min) || kl_core_json_int(s,n,"max",&max) ||
            kl_core_json_int(s,n,"step",&step) || kl_core_json_int(s,n,"value",&value) ||
            min < -1000000 || max > 1000000 || min>=max || step<1 || step>max-min ||
            value<min || value>max || (value-min)%step) return -1;
        web->ranges[web->count-1]=(web_range){min,step,(max-min)/step};
        snprintf(f->value,sizeof(f->value),"%ld",value);
        return 0;
    }
    return web_action(f) || is(f,"text") || is(f,"email") || is(f,"tel") ||
           is(f,"number") || is(f,"password") ? 0 : -1;
}

static int receive_snapshot(kl_login *d) {
    web_browser *browser=&d->browser;
    if (browser->poll_at || d->expected<8) return -1;
    unsigned w=d->bytes[4]*256+d->bytes[5], h=d->bytes[6]*256+d->bytes[7];
    if (!w && !h && d->expected==8) {
        if (!browser->snapshot) return -1;
    } else {
        if (w!=WEB_WIDTH || h!=WEB_HEIGHT || d->expected!=WEB_SNAPSHOT) return -1;
        if (!browser->snapshot) d->deadline=seconds()+175;
        if (!browser->snapshot || memcmp(browser->snapshot,d->bytes,WEB_SNAPSHOT)) {
            // Transfer the received allocation. clear_frame wipes the old page.
            unsigned char *old=browser->snapshot;
            browser->snapshot=d->bytes;
            d->bytes=old;
            // Do not replay a tap against a page which has since changed.
            browser->deferred=0;
            if (!old || browser->loading) {
                const unsigned char *pixels=browser->snapshot+8;
                size_t i=0;
                while (i<WEB_WIDTH*WEB_HEIGHT && pixels[i]>=230) ++i;
                browser->loading=i==WEB_WIDTH*WEB_HEIGHT;
            }
            d->redraw=1;
        }
    }
    browser->polling=0;
    d->notice=NULL;
    browser->poll_at=login_ms()+1500;
    return 1;
}

static uint32_t web_u32(const unsigned char *p) {
    uint32_t n;
    memcpy(&n,p,sizeof(n));
    return ntohl(n);
}

/* stb's PNG loader grows the inflate buffer beyond the header's dimensions.
   Check the very same IDAT stream with a hard output bound first. Even for
   RGBA16 and Adam7 there are at most eight bytes/pixel and seven filters/row. */
static int bounded_png(const unsigned char *src,size_t n,int w,int h) {
    if (n<45 || web_u32(src+8)!=13 || memcmp(src+12,"IHDR",4)) return 0;
    char *idat=malloc(n);
    if (!idat) return 0;
    int valid=0, used=0;
    for (size_t at=33;n-at>=12;) {
        size_t len=web_u32(src+at);
        const unsigned char *type=src+at+4;
        if (len>n-at-12 || !memcmp(type,"IHDR",4) || !memcmp(type,"CgBI",4) ||
            !memcmp(type,"acTL",4)) break;
        if (!memcmp(type,"IDAT",4)) {
            memcpy(idat+used,src+at+8,len);
            used+=len;
        } else if (!memcmp(type,"IEND",4)) {
            if (!used || len || n-at!=12) break;
            int limit=(w*8+7)*h;
            char *decoded=malloc(limit);
            if (decoded) {
                valid=stbi_zlib_decode_buffer(decoded,limit,idat,used)>0;
                erase(decoded,limit);
                free(decoded);
            }
            break;
        }
        at+=len+12;
    }
    erase(idat,used);
    free(idat);
    return valid;
}

static int web_image(web_form *web,const unsigned char *src,size_t n,int overlay) {
    if (n<12 || n>MAX_WEB_IMAGE) return 0;
    int png=!memcmp(src,"\x89PNG\r\n\x1a\n",8);
    if (!png && (memcmp(src,"\xff\xd8\xff",3) || memcmp(src+n-2,"\xff\xd9",2))) return 0;
    int w,h,channels,dw,dh;
    if (!stbi_info_from_memory(src,n,&w,&h,&channels) || w<=0 || h<=0 || w>512 || h>256 ||
        (overlay && (!png || (channels!=2 && channels!=4) || h!=web->ih || w>=web->iw)) ||
        (png && !bounded_png(src,n,w,h))) return 0;
    unsigned char *pixels=stbi_load_from_memory(src,n,&dw,&dh,&channels,2);
    if (!pixels || dw!=w || dh!=h) {
        stbi_image_free(pixels);
        return 0;
    }
    if (overlay) {
        web->ow=w;
        web->overlay=pixels;
        return 1;
    }
    // Composite transparency on white and keep only the grayscale plane.
    for (int i=0;i<w*h;++i) pixels[i]=255-((255-pixels[2*i])*pixels[2*i+1]+127)/255;
    erase(pixels+w*h,w*h);
    web->pixels=pixels;
    web->iw=w;
    web->ih=h;
    return 1;
}

static int receive_web(kl_login *d) {
    const char *data=(const char *)d->bytes;
    char host[sizeof(d->host)];
    if (d->submitted_phone!=PHONE_DEVICE || (!d->direct_web && !*d->host)) return -1;
    if (d->web) {
        web_form *web=d->web;
        size_t length=web->iw*web->ih;
        if (!web->canvas.reply_until || d->expected!=4+length || memcmp(data,"KLC4",4)) return -1;
        web->canvas.reply_until=0;
        /* Drain obsolete replies, but never show them after a release,
           cancellation or a more recent stepper adjustment. */
        if (web->canvas.end || web->canvas.input_queued) return 1;
        memcpy(web->pixels,data+4,length);
        web->canvas.dirty=d->redraw=1;
        return 1;
    }
    if (d->expected>=4 && !memcmp(data,"KLB1",4)) return receive_snapshot(d);
    if (d->assist_state==ASSIST_ACTIVE || d->browser.snapshot) return -1;
    size_t json_len=d->expected, image_len=0, overlay_len=0;
    unsigned cw=0,ch=0;
    if (d->expected>=12 && !memcmp(data,"KLC3",4)) {
        json_len=web_u32(d->bytes+4);
        cw=d->bytes[8]*256+d->bytes[9];
        ch=d->bytes[10]*256+d->bytes[11];
        if (!cw || cw>512 || !ch || ch>256 || json_len>d->expected-12 ||
            cw*ch!=d->expected-12-json_len) return -1;
        data+=12;
    } else if (d->expected>=12 && !memcmp(data,"KLC2",4)) {
        json_len=web_u32(d->bytes+4);
        image_len=web_u32(d->bytes+8);
        if (json_len>=d->expected-12 || !image_len || image_len>=d->expected-12-json_len) return -1;
        overlay_len=d->expected-12-json_len-image_len;
        if (overlay_len>MAX_WEB_IMAGE) return -1;
        data+=12;
    } else if (d->expected>=8 && !memcmp(data,"KLC1",4)) {
        json_len=web_u32(d->bytes+4);
        if (json_len>=d->expected-8) return -1;
        image_len=d->expected-8-json_len;
        data+=8;
    }
    if (!json_len || json_len>MAX_WEB_PROMPT || image_len>MAX_WEB_IMAGE ||
        kl_core_json_str(data,json_len,"host",host,sizeof(host))) return -1;
    if (d->direct_web) {
        /* Only a revision-bound authorization worker can change the displayed
           origin between pages. All classic forms keep their exact-host check. */
        if (!d->opening || !*host || strspn(host,"abcdefghijklmnopqrstuvwxyz0123456789.:-")!=strlen(host)) return -1;
        strcpy(d->host,host);
    } else if (strcmp(host,d->host)) return -1;
    web_form *web=calloc(1,sizeof(*web));
    if (!web) return -1;
    if (kl_core_json_str(data,json_len,"title",web->title,sizeof(web->title)) ||
        kl_core_json_array_view(data,json_len,"items",add_web,web)) {
        free_web_form(web);
        return -1;
    }
    int actions=0;
    for (int i=0;i<web->count;++i) {
        actions+=web_action(web->items+i);
        if (is(web->items+i,"image")) web->point=1;
    }
    const unsigned char *image=(const unsigned char *)data+json_len;
    if (!actions || (web->point && (!image_len || actions!=1)) ||
        ((overlay_len || cw) && (web->count!=2 || !is(web->items,"range") || !is(web->items+1,"submit"))) ||
        (image_len && !web_image(web,image,image_len,0)) ||
        (overlay_len && !web_image(web,image+image_len,overlay_len,1))) {
        free_web_form(web);
        return -1;
    }
    if (cw) {
        if (!(web->pixels=malloc(cw*ch))) { free_web_form(web); return -1; }
        memcpy(web->pixels,image,cw*ch);
        web->iw=cw;
        web->ih=ch;
        web->canvas.active=web->canvas.dirty=1;
    }
    d->web=web;
    d->edit=-1;
    d->notice=NULL;
    d->deadline=seconds()+175;
    d->redraw=1;
    return 1;
}

static int challenge(kl_login *d, int fd) {
    if (fd < 0) return 0;
    if (d->frame == SUBMISSION) {
        ssize_t n = send(fd,d->bytes+d->received,d->expected-d->received,MSG_NOSIGNAL|MSG_DONTWAIT);
        if (n <= 0) return n < 0 && transient() ? 0 : -1;
        d->received += (size_t)n;
        if (d->received < d->expected) return 0;
        clear_frame(d);
    }
    if (!d->bytes) {
        uint32_t length;
        ssize_t n = recv(fd,&length,4,MSG_PEEK|MSG_DONTWAIT);
        if (!n && d->web && d->web->canvas.active) return -1;
        if (n != 4) return n < 0 && !transient() ? -1 : 0;
        if (recv(fd,&length,4,MSG_DONTWAIT) != 4) return -1;
        length = ntohl(length);
        unsigned tag = length >> 30;
        if ((tag==3)!=(d->submitted_phone==PHONE_DEVICE && d->job.pid)) return -1;
        d->frame = tag==3 ? WEB_FORM : tag==2 ? FORM : tag==1 ? PHONE : PICTURE;
        d->expected = length & 0x3fffffffu;
        if (d->web && d->web->canvas.active && d->expected!=4u+d->web->iw*d->web->ih) return -1;
        if (d->frame==WEB_FORM && (!d->expected ||
            (d->expected>12+MAX_WEB_PROMPT+2*MAX_WEB_IMAGE && d->expected!=WEB_SNAPSHOT))) return -1;
        if (d->frame==PHONE && (!d->expected || d->expected>MAX_PHONE)) return -1;
        if ((d->frame!=WEB_FORM && d->expected>MAX_PROMPT) ||
            (d->frame==FORM && (!d->opening || !d->expected))) return -1;
        d->received = 0;
        d->bytes = malloc(d->expected+1);
        if (!d->bytes) return -1;
    }
    while (d->received < d->expected) {
        ssize_t n = recv(fd,d->bytes+d->received,d->expected-d->received,MSG_DONTWAIT);
        if (n <= 0) return n < 0 && transient() ? 0 : -1;
        d->received += (size_t)n;
    }
    if (d->frame == PHONE || d->frame == WEB_FORM) {
        int result = d->frame==PHONE ? receive_phone(d) : receive_web(d);
        clear_frame(d);
        return result;
    }
    if (d->frame == FORM) {
        d->bytes[d->expected] = 0;
        int result = reply(d,(const char *)d->bytes,d->expected);
        clear_frame(d);
        if (result != KL_LOGIN_WAIT || !waiting_form(d)) return -1;
        d->deadline = seconds()+175;
        d->redraw = 1;
        return 1;
    }
    if (d->expected) {
        int channels;
        if (!stbi_info_from_memory(d->bytes,d->expected,&d->iw,&d->ih,&channels) ||
            d->iw <= 0 || d->ih <= 0 || d->iw > 2048 || d->ih > 1024 ||
            !(d->image=stbi_load_from_memory(d->bytes,d->expected,&d->iw,&d->ih,&channels,1))) return -1;
    }
    clear_frame(d);
    d->edit = MAX_FIELDS;
    kl_core_text_input_init_with_limit(&d->entry,"",96);
    kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_ENGLISH);
    kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_NUMBER);
    d->notice = "输入验证码";
    d->deadline = seconds()+115;
    d->redraw = 1;
    return 1;
}

kl_login *kl_login_challenge(kl_worker *reader) {
    int fd = channel(reader);
    uint32_t length;
    if (fd < 0 || recv(fd,&length,4,MSG_PEEK|MSG_DONTWAIT) != 4) return NULL;
    kl_login *d = calloc(1,sizeof(*d));
    if (d) { d->reader = reader; d->edit = -1; d->deadline = seconds()+10; }
    return d;
}

static int has(box b, int x, int y) {
    return x>=b.x && x<b.x+b.w && y>=b.y && y<b.y+b.h;
}
static int cookie_editor(const kl_login *d) {
    return d->phone==PHONE_WEB && d->edit==MAX_FIELDS;
}
static field *editing(const kl_login *d) {
    if (d->edit<0 || d->edit==MAX_FIELDS) return NULL;
    return (d->web ? d->web->items : d->fields)+d->edit;
}
static unsigned keyboard(const kl_login *d) {
    const field *f=editing(d);
    return KL_CORE_TEXT_KEYBOARD_DAV | (d->entry.upper ? KL_CORE_TEXT_KEYBOARD_UPPER : 0) |
           (d->browser.snapshot || (d->web && f && is(f,"password")) ? KL_CORE_TEXT_KEYBOARD_PASSWORD : 0) |
           (cookie_editor(d) ? KL_CORE_TEXT_KEYBOARD_PRIVATE_ASCII : 0);
}
static int back(kl_login *d) {
    if (d->portal.reading && !d->job.pid) {
        close_portal(d);
        return KL_LOGIN_CANCEL;
    }
    if (d->portal.active) { close_portal(d); return KL_LOGIN_WAIT; }
    if (d->assist_state==ASSIST_CONFIRM || d->assist_state==ASSIST_OFFLINE) {
        d->assist_state=ASSIST_NONE;
        d->assist_socket=0;
        d->assist_action=(box){0};
        return KL_LOGIN_WAIT;
    }
    if (d->edit < 0 || (d->edit == MAX_FIELDS && !d->phone && !d->browser.snapshot)) return KL_LOGIN_CANCEL;
    d->edit = -1;
    erase(&d->entry,sizeof(d->entry));
    return KL_LOGIN_WAIT;
}
// Match the phone channel's ASCII-graphic constraint before responding.
// This lets the user correct a space or a full-width character in place.
static int valid_code(const char *value) {
    for (const unsigned char *s=(const unsigned char *)value; *s; ++s)
        if (*s<33 || *s>126) return 0;
    return 1;
}
static int valid_cookie_pair(const char *value) {
    size_t n=strspn(value,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-");
    return n>0 && n<=64 && value[n]=='=' && value[n+1] && strlen(value)<=COOKIE_LIMIT &&
           strncasecmp(value,"password=",9) && strncasecmp(value,"passwd=",7) &&
           strncasecmp(value,"pwd=",4) && !strpbrk(value,";,\"\\") && valid_code(value);
}
static int send_answer(kl_login *d,const char *value) {
    int manual=cookie_editor(d);
    if (d->device_grant && (manual || strcmp(value,"confirmed"))) return KL_LOGIN_CANCEL;
    int assist=d->phone==PHONE_WEB && !manual && !strcmp(value,"assist");
    if (assist && d->assist_state!=ASSIST_CONFIRM) return KL_LOGIN_CANCEL;
    int device=assist || (d->phone==PHONE_WEB && !manual && !strcmp(value,"device"));
    if (manual) {
        if (!valid_cookie_pair(value)) {
            d->cookie_error="格式有误，请只输入一项 name=value";
            return KL_LOGIN_WAIT;
        }
    } else if (!*value || strlen(value)>96 || strpbrk(value,"\r\n") ||
               (d->phone==PHONE_CODE && !valid_code(value))) return KL_LOGIN_WAIT;
    char answer[COOKIE_LIMIT+sizeof("cookie \n")];
    int n=assist ? snprintf(answer,sizeof(answer),"assist:%llu\n",(unsigned long long)d->assist_socket) :
                 snprintf(answer,sizeof(answer),"%s%s\n",manual?"cookie ":"",value);
    int fd=channel(d->reader ? d->reader : &d->job);
    int sent=send(fd,answer,n,MSG_NOSIGNAL|MSG_DONTWAIT);
    erase(answer,sizeof(answer));
    erase(&d->entry,sizeof(d->entry));
    if (sent!=n) return KL_LOGIN_CANCEL;
    stbi_image_free(d->image);
    d->image=NULL;
    d->edit=-1;
    d->deadline=seconds()+(device?75:30);
    d->assist_state=assist?ASSIST_ACTIVE:ASSIST_NONE;
    d->assist_socket=0;
    d->notice=assist ? "正在电脑上打开登录页…" :
              device ? "正在打开网页登录…" : d->phone==PHONE_LINK ? "正在返回…" : "正在验证…";
    d->submitted_phone=device?PHONE_DEVICE:manual?PHONE_COOKIE:d->phone;
    d->phone=PHONE_NONE;
    erase(d->target,sizeof(d->target));
    erase(d->qr,sizeof(d->qr));
    if (!device) erase(d->host,sizeof(d->host));
    return d->reader ? KL_LOGIN_ANSWER : KL_LOGIN_WAIT;
}

static int edit_answer(kl_login *d,int manual) {
    if (kl_core_text_input_init_with_limit(&d->entry,"",manual?COOKIE_LIMIT:96)) return KL_LOGIN_CANCEL;
    d->cookie_error=NULL;
    kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_ENGLISH);
    d->edit=MAX_FIELDS;
    return KL_LOGIN_WAIT;
}

static int selected_book(const char *s,size_t n,void *owner) {
    browser_portal *p=owner;
    char chapter[25],book[25];
    if (p->selected>=8 || kl_core_json_str(s,n,"title",p->titles[p->selected],193) ||
        kl_core_json_str(s,n,"bookId",book,sizeof(book)) || !*book ||
        kl_core_json_str(s,n,"chapterId",chapter,sizeof(chapter))) return -1;
    size_t len=strlen(book);
    strcpy(p->suffixes[p->selected],len>5?book+len-5:book);
    p->results[p->selected++]=*chapter?"含章节":"仅书目";
    return 0;
}

static int selected_result(const char *s,size_t n,void *owner) {
    browser_portal *p=owner;
    char status[32];
    if (p->completed>=p->selected || kl_core_json_str(s,n,"status",status,sizeof(status))) return -1;
    if (!strcmp(status,"located") || !strcmp(status,"added")) ++p->updated;
    if (!strcmp(status,"kept")) ++p->kept;
    p->results[p->completed++]=!strcmp(status,"located")?"已定位章节":
        !strcmp(status,"added")?"已加入书架":!strcmp(status,"kept")?"保留原记录":
        !strcmp(status,"missing")?"未找到章节":!strcmp(status,"unreadable")?"正文不可读":
        !strcmp(status,"timeout")?"请求超时":"未能匹配";
    return 0;
}

static void import_selection(kl_login *d) {
    browser_portal *p=&d->portal;
    char source[sizeof(d->source)*6+3];
    p->error="请重新打开书源，再同步书目";
    if (strlen(d->approved_revision)!=64 || strspn(d->approved_revision,"0123456789abcdef")!=64 ||
        kl_core_json_quote(d->source,source,sizeof(source))<0) return;
    size_t cap=strlen(p->selection)+sizeof(source)+256;
    char *request=malloc(cap);
    if (!request) return;
    int len=snprintf(request,cap,"{\"op\":\"phone_shelf\",\"source\":%s,\"revision\":\"%s\",\"books\":%s}",
                     source,d->approved_revision,p->selection);
    if (len>0 && (size_t)len<cap && !kl_worker_start(&p->job,d->program,d->state,request,len)) {
        p->error=NULL;
        p->importing=1;
        p->started=seconds();
        p->first=0;
    }
    free(request);
}

static int reading_frame(const kl_worker *frame,void *context) {
    kl_login *d=context;
    browser_portal *p=&d->portal;
    char type[16];
    const char *s=frame->reply;
    size_t n=frame->length;
    if (kl_core_json_str(s,n,"type",type,sizeof(type))) {
        int ok=0;
        return kl_core_json_bool(s,n,"ok",&ok) || !ok; /* worker's terminal reply */
    }
    if (!strcmp(type,"ready") && !*p->address) {
        char key[44]={0};
        uint8_t work[qrcodegen_BUFFER_LEN_MAX];
        int valid=portal_address(p,s,n) && !kl_core_json_str(s,n,"key",key,sizeof(key)) &&
                  strlen(key)==43 && strspn(key,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")==43;
        if (valid) {
            snprintf(p->pairing,sizeof(p->pairing),"%s/#%s.%s",p->address,p->input?"input1":"read1",key);
            valid=qrcodegen_encodeText(p->pairing,work,p->qr,qrcodegen_Ecc_MEDIUM,
                                     qrcodegen_VERSION_MIN,qrcodegen_VERSION_MAX,qrcodegen_Mask_AUTO,true);
        }
        erase(key,sizeof(key));
        erase(work,sizeof(work));
        if (!valid) return -1;
        /* This portal owns the display now. Release the source's interactive
           transaction instead of keeping it (and its deadline) alive. */
        if (!p->input) {
            kl_worker_close(&d->job);
            clear_form(d);
            erase(d->target,sizeof(d->target));
            erase(d->qr,sizeof(d->qr));
        }
    } else if (!strcmp(type,"connected") && *p->address && !p->connected) {
        p->connected=1;
        erase(p->qr,sizeof(p->qr));
        erase(p->pairing,sizeof(p->pairing));
    } else if ((!strcmp(type,"fill") || !strcmp(type,"login")) && p->input && p->connected && !*p->account) {
        p->login=!strcmp(type,"login");
        if (p->login && (!p->job.interactive || d->signed_in)) return -1;
        if (kl_core_json_str(s,n,"account",p->account,sizeof(p->account)) || !*p->account ||
            kl_core_json_str(s,n,"password",p->password,sizeof(p->password)) || !*p->password) return -1;
    } else if (!strcmp(type,"shelf") && p->reading && p->connected && !p->selection) {
        kl_core_json_field books={"books",{0}};
        if (kl_core_json_fields(s,n,&books,1) || !books.value.text || books.value.length>16384 ||
            kl_core_json_array_view(s,n,"books",selected_book,p) || !p->selected) return -1;
        p->selection=strndup(books.value.text,books.value.length);
        if (!p->selection) return -1;
        phone_chapter_clear(&p->chapter);
    } else if (!strcmp(type,"chapter") && p->reading && p->connected) {
        phone_chapter *c=&p->chapter;
        phone_chapter_clear(c);
        c->body=malloc(PHONE_CHAPTER_BYTES+1);
        if (!c->body || kl_core_json_str(s,n,"title",c->title,sizeof(c->title)) || !*c->title ||
            kl_core_json_str(s,n,"text",c->body,PHONE_CHAPTER_BYTES+1) || !*c->body) return -1;
    } else return -1;
    erase(frame->reply,n);
    d->touched=0;
    d->redraw=1;
    return 0;
}

static int poll_portal(kl_login *d) {
    browser_portal *p=&d->portal;
    if (p->error) return KL_LOGIN_WAIT;
    if (p->reviewing) {
        if (!p->importing) return KL_LOGIN_WAIT;
        int ready=kl_worker_poll(&p->job);
        if (!ready && seconds()-p->started<135) return KL_LOGIN_WAIT;
        if (ready<=0 || kl_core_json_array_view(p->job.reply,p->job.length,"result.books",selected_result,p) ||
            p->completed!=p->selected) p->error="同步中断，请检查书架和书源";
        kl_worker_close(&p->job);
        p->importing=0;
        d->redraw=1;
        return KL_LOGIN_WAIT;
    }
    if (p->review) {
        if (seconds()-p->started>=120) {
            close_portal(d);
            d->touched=0;
            d->notice="已清空超时的手机输入";
        }
        return KL_LOGIN_WAIT;
    }
    int reading=p->reading;
    int input=p->input;
    const char *error=input?"手机登录已取消或超时，请返回重试":!reading?"授权页已关闭，请返回重试":
        p->connected?"手机伴读已结束":"伴读未连接，请返回重试";
    int done=(reading || input)?kl_worker_poll_frames(&p->job,reading_frame,d):kl_worker_poll(&p->job);
    if (!done && input && p->login) {
        /* Only this already-approved local form determines the action, field
           names and revision. The portal gets a one-byte verdict, never a session. */
        account_form form;
        p->input=p->active=0;
        p->receipt=1;
        int failed=!account_fields(d,&form) || start_request(d,"submit",form.button,&form);
        erase(p->account,sizeof(p->account));
        erase(p->password,sizeof(p->password));
        if (p->job.reply) erase(p->job.reply,p->job.capacity);
        if (failed) {
            portal_receipt(d,"");
            d->notice="无法提交，请重试";
        }
        d->redraw=1;
        return KL_LOGIN_WAIT;
    }
    const char *reply=p->job.reply;
    const char *line=p->job.length ? memchr(reply,'\n',p->job.length) : NULL;
    if (done>0 && reading && p->selection) {
        kl_worker_close(&p->job);
        p->reviewing=1;
        p->connected=0;
        d->redraw=1;
        return KL_LOGIN_WAIT;
    }
    if (done<0 || (reading && done)) goto failed;
    if (!reading && !input && !*p->address && line) {
        if (!portal_ready(p,line-reply)) goto failed;
        d->redraw=1;
    }
    time_t now=seconds();
    if (now!=p->checked) {
        char ip[INET_ADDRSTRLEN],mask[INET_ADDRSTRLEN];
        p->checked=now;
        if (portal_wifi(ip,mask) || strcmp(ip,p->ip) || strcmp(mask,p->mask)) {
            error="Wi-Fi 连接已变化，请返回重试";
            goto failed;
        }
    }
    if (!done) {
        if (!*p->address && now-p->started>10) goto failed;
        if (!input && *p->address && p->job.interactive) {
            char marker;
            if (recv(channel(&p->job),&marker,1,MSG_DONTWAIT)==1) {
                if (marker!='?') goto failed;
                p->active=0;
                p->receipt=1;
                erase(p->pin,sizeof(p->pin));
                erase(p->qr,sizeof(p->qr));
                d->redraw=1;
                return send_answer(d,"confirmed");
            }
        }
        return KL_LOGIN_WAIT;
    }
    if (input && p->login) goto failed;
    if (input) {
        if (!*p->account || !*p->password || !account_fields(d,NULL)) goto failed;
        if (p->job.reply) erase(p->job.reply,p->job.capacity);
        kl_worker_close(&p->job);
        p->review=1;
        p->started=seconds();
        d->touched=0;
        d->redraw=1;
        return KL_LOGIN_WAIT;
    }
    int confirmed=0;
    if (!line || kl_core_json_bool(line+1,p->job.length-(line+1-reply),"result.confirmed",&confirmed) ||
        !confirmed) goto failed;
    close_portal(d);
    if (d->phone==PHONE_CODE) return edit_answer(d,0);
    return send_answer(d,"confirmed");
failed:
    close_portal(d);
    p->active=1;
    p->reading=reading;
    p->input=input;
    p->error=error;
    return KL_LOGIN_WAIT;
}

/* Only the quantized range setting crosses this private channel. No
   coordinates, timestamps, text fields or automatic form submissions. */
static int canvas_send(kl_login *d,const char *action,int value) {
    if (d->bytes || d->web->canvas.reply_until) return KL_LOGIN_CANCEL;
    unsigned char *packet=malloc(4+32);
    if (!packet) return KL_LOGIN_CANCEL;
    int n=snprintf((char *)packet+4,32,"%s %d",action,value);
    if (n<1 || n>=32) { free(packet); return KL_LOGIN_CANCEL; }
    queue_packet(d,packet,n);
    d->web->canvas.reply_until=login_ms()+5000;
    return KL_LOGIN_WAIT;
}

static int canvas_poll(kl_login *d) {
    web_canvas *c=&d->web->canvas;
    if (c->reply_until) {
        int fd=channel(&d->job);
        if (fd<0 || login_ms()>=c->reply_until || challenge(d,fd)<0) return KL_LOGIN_CANCEL;
        if (c->reply_until) return KL_LOGIN_WAIT;
    }
    if (c->moved) {
        c->moved=0;
        return canvas_send(d,"pointermove",c->value);
    }
    if (c->end) {
        const char *end=c->end;
        c->end=NULL;
        return canvas_send(d,end,atoi(d->web->items->value));
    }
    if (c->input_queued) {
        c->input_queued=0;
        return canvas_send(d,"input",atoi(d->web->items->value));
    }
    return KL_LOGIN_WAIT;
}

static int submit_web(kl_login *d,int index) {
    web_form *web=d->web;
    if (web->canvas.active && (web->drag || web->canvas.reply_until || web->canvas.dirty))
        return KL_LOGIN_WAIT;
    if (d->bytes || d->submitted_phone!=PHONE_DEVICE) return KL_LOGIN_CANCEL;
    if (web->point && !web->selected) return KL_LOGIN_WAIT;
    unsigned char *packet=malloc(MAX_WEB_PROMPT+5);
    if (!packet) return KL_LOGIN_CANCEL;
    char *request=(char *)packet+4;
    size_t n=web->point
        ? snprintf(request,MAX_WEB_PROMPT,"{\"index\":%d,\"x\":%d,\"y\":%d,\"values\":[",index,web->px,web->py)
        : snprintf(request,MAX_WEB_PROMPT,"{\"index\":%d,\"values\":[",index);
    int link=is(web->items+index,"link");
    // A navigation link must never forward even partially filled fields.
    for (int i=0;i<web->count;++i) {
        const field *f=web->items+i;
        const char *value=link || web_action(f) ? "" : f->value;
        if (i) request[n++]=',';
        if (n>=MAX_WEB_PROMPT-2 || kl_core_json_quote(value,request+n,MAX_WEB_PROMPT-1-n)<0) {
            erase(packet,MAX_WEB_PROMPT+5);
            free(packet);
            d->notice="输入内容过长，请缩短后重试";
            return KL_LOGIN_WAIT;
        }
        n+=strlen(request+n);
    }
    request[n++]=']';
    request[n++]='}';
    queue_packet(d,packet,n);
    clear_web(d);
    d->deadline=seconds()+30;
    d->notice=link?"正在打开网页…":"正在登录…";
    return KL_LOGIN_WAIT;
}

/* The hit test must sample the same source pixel as the renderer. */
static int web_sample(int pos,int src,int dst) {
    return (2*pos+1)*src/(2*dst);
}

/* One geometry for painting, hit testing and quantization. The entire strip
   between the two buttons is touchable, including the ends of the thumb. */
typedef struct { box name,minus,rail,plus,value; int left,span; } range_layout;
static range_layout range_geometry(box cell) {
    range_layout g;
    int side=cell.h, readout=cell.w/6;
    g.name=(box){cell.x,cell.y,cell.w/4-side/6,side};
    g.minus=(box){cell.x+cell.w/4,cell.y,side,side};
    g.value=(box){cell.x+cell.w-readout,cell.y,readout,side};
    g.plus=(box){g.value.x-side,cell.y,side,side};
    g.rail=(box){g.minus.x+side,cell.y,g.plus.x-g.minus.x-side,side};
    g.left=g.rail.x+side/3;
    g.span=g.rail.w-2*(side/3)-1;
    return g;
}

static int range_step(box cell,int x,int y) {
    range_layout g=range_geometry(cell);
    return has(g.plus,x,y)-has(g.minus,x,y);
}

static void adjust_range(kl_login *d,int i,int value) {
    web_range r=d->web->ranges[i];
    int high=r.min+r.intervals*r.step;
    if (value<r.min) value=r.min;
    if (value>high) value=high;
    field *f=d->web->items+i;
    if (value==atoi(f->value)) return;
    snprintf(f->value,sizeof(f->value),"%d",value);
    d->redraw=1;
}

static int range_position(const field *item,web_range r,int span) {
    int tick=(atoi(item->value)-r.min)/r.step;
    return ((int64_t)tick*span+r.intervals/2)/r.intervals;
}

/* Keep the full strip in the image at both endpoints. Only the value
   selected by the reader controls its position. */
static box overlay_geometry(const web_form *web,box image) {
    int width=(web->ow*image.w+web->iw/2)/web->iw;
    if (width<1) width=1;
    if (width>=image.w) width=image.w-1;
    int x=image.x+range_position(web->items,web->ranges[0],image.w-width);
    return (box){x,image.y,width,image.h};
}

static void move_range(kl_login *d,int x) {
    int i=d->web->drag-1;
    web_range r=d->web->ranges[i];
    range_layout g=range_geometry(d->web->items[i].cell);
    if (d->web->grab) {
        box image=d->web->image;
        g.left=image.x+d->web->grab-1;
        g.span=image.w-(d->web->canvas.active?1:overlay_geometry(d->web,image).w);
    }
    if (g.span<=0) return;
    int pos=x<g.left?0:x>g.left+g.span?g.span:x-g.left;
    int tick=((int64_t)pos*r.intervals+g.span/2)/g.span;
    adjust_range(d,i,r.min+tick*r.step);
}

static void begin_range(kl_login *d,int x,int y) {
    web_form *web=d->web;
    if (!web || d->edit>=0) return;
    web->grab=0;
    if ((web->overlay || web->canvas.active) && has(web->image,x,y)) {
        web->grab=1;
        if (web->overlay) {
            box strip=overlay_geometry(web,web->image);
            web->grab+=has(strip,x,y)?x-strip.x:strip.w/2;
        }
        web->drag=1;
        web->original=atoi(web->items[0].value);
        web->preview_at=0;
        move_range(d,x);
        return;
    }
    for (int i=0;i<web->count;++i) {
        field *f=web->items+i;
        if (!is(f,"range") || !has(f->cell,x,y) || !has(range_geometry(f->cell).rail,x,y)) continue;
        web->drag=i+1;
        web->original=atoi(f->value);
        web->preview_at=0;
        move_range(d,x);
        break;
    }
}

static int tap_web(kl_login *d,int x,int y) {
    web_form *web=d->web;
    box b=web->image;
    if (web->point && has(b,x,y)) {
        web->px=web_sample(x-b.x,web->iw,b.w);
        web->py=web_sample(y-b.y,web->ih,b.h);
        web->selected=1;
        return KL_LOGIN_WAIT; /* Never submit a tap before explicit confirmation. */
    }
    if (has(web->prev,x,y) && web->page) --web->page;
    else if (has(web->next,x,y) && web->page+1<web->pages) ++web->page;
    else for (int i=0;i<web->count;++i) {
        field *f=web->items+i;
        if (!has(f->cell,x,y)) continue;
        if (web_action(f)) return submit_web(d,i);
        if (is(f,"range")) {
            int offset=range_step(f->cell,x,y);
            int prior=atoi(f->value);
            adjust_range(d,i,prior+offset*web->ranges[i].step);
            if (web->canvas.active && atoi(f->value)!=prior)
                web->canvas.adjusting=web->canvas.input_queued=1;
            break;
        }
        if (kl_core_text_input_init_with_limit(&d->entry,f->value,sizeof(f->value)-1)) return KL_LOGIN_CANCEL;
        d->edit=i;
        d->notice=NULL;
        kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_ENGLISH);
        if (is(f,"tel") || is(f,"number")) kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_NUMBER);
        break;
    }
    return KL_LOGIN_WAIT;
}

static int browser_command(kl_login *d,const char *command,const char *value) {
    if (!d->browser.poll_at || d->bytes) return KL_LOGIN_WAIT;
    size_t n=strlen(command), m=value?strlen(value):0;
    unsigned char *packet=malloc(4+n+m);
    if (!packet) return KL_LOGIN_CANCEL;
    memcpy(packet+4,command,n);
    if (value) {
        memcpy(packet+4+n,value,m);
        erase(&d->entry,sizeof(d->entry));
        d->edit=-1;
    }
    queue_packet(d,packet,n+m);
    d->browser.poll_at=0;
    d->browser.polling=!strcmp(command,"poll");
    if (!d->browser.polling) d->deadline=seconds()+175;
    if (!strcmp(command,"done")) {
        clear_web(d);
        d->notice="正在验证登录状态…";
        d->redraw=1;
        d->deadline=seconds()+30;
    }
    return KL_LOGIN_WAIT;
}

static int tap_browser(kl_login *d,int x,int y) {
    web_browser *browser=&d->browser;
    if (browser->loading) return KL_LOGIN_WAIT;
    if (browser->polling && !browser->deferred) {
        browser->deferred=1;
        browser->tap_x=x;
        browser->tap_y=y;
    }
    if (!browser->poll_at) return KL_LOGIN_WAIT;
    if (has(browser->buttons[0],x,y)) return browser_command(d,"scroll -320",NULL);
    if (has(browser->buttons[1],x,y)) return browser_command(d,"scroll 320",NULL);
    // The renderer requires a page interaction before confirming a session.
    if (!browser->interacted && (has(browser->buttons[2],x,y) || has(browser->buttons[3],x,y)))
        return KL_LOGIN_WAIT;
    if (has(browser->buttons[2],x,y)) {
        if (kl_core_text_input_init_with_limit(&d->entry,"",KL_CORE_TEXT_INPUT_STORAGE_BYTES)) return KL_LOGIN_CANCEL;
        kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_ENGLISH);
        d->edit=MAX_FIELDS;
        d->notice=NULL;
        d->redraw=1;
        d->deadline=seconds()+175;
    } else if (has(browser->buttons[3],x,y)) {
        return browser_command(d,"done",NULL);
    } else if (has(browser->viewport,x,y)) {
        box v=browser->viewport;
        if (!browser->interacted) {
            browser->interacted=1;
            d->redraw=1;
        }
        char command[32];
        snprintf(command,sizeof(command),"tap %d %d",
                 (2*(x-v.x)+1)*WEB_WIDTH/(2*v.w),(2*(y-v.y)+1)*WEB_HEIGHT/(2*v.h));
        return browser_command(d,command,NULL);
    }
    return KL_LOGIN_WAIT;
}

// Probe only on explicit taps. Connecting here would consume the one-shot
// listener. The worker validates the peer independently before opening a page.
static ino_t assist_ready(void) {
    struct stat dir, socket;
    if (lstat("/var/run/kindle-legado-assist",&dir) || !S_ISDIR(dir.st_mode) ||
        dir.st_uid || (dir.st_mode&077) ||
        lstat("/var/run/kindle-legado-assist/ready.sock",&socket) || !S_ISSOCK(socket.st_mode) ||
        socket.st_uid || (socket.st_mode&077)) return 0;
    return socket.st_ino;
}

static int tap(kl_login *d,int w,int h,int x,int y) {
    if (has(d->back,x,y)) return back(d);
    if (d->portal.reviewing && !d->portal.error && !d->portal.importing) {
        browser_portal *p=&d->portal;
        if (has(p->more,x,y)) p->first=p->first+p->limit<p->selected?p->first+p->limit:0;
        else if (has(d->approve,x,y)) {
            if (p->completed) return KL_LOGIN_SHELF;
            import_selection(d);
        }
        d->redraw=1;
        return KL_LOGIN_WAIT;
    }
    if (d->portal.review && has(d->approve,x,y)) {
        account_form form;
        if (seconds()-d->portal.started>=120 || !account_fields(d,&form)) return back(d);
        int failed=start_request(d,"submit",form.button,&form);
        close_portal(d);
        if (failed) d->notice="无法提交，请重试";
        return KL_LOGIN_WAIT;
    }
    if (d->portal.reading && d->portal.chapter.body && y>=d->back.h) {
        d->redraw=phone_chapter_turn(&d->portal.chapter,x>=w/3);
        return KL_LOGIN_WAIT;
    }
    if (d->portal.active) return KL_LOGIN_WAIT;
    if (has(d->phone_input,x,y) && account_fields(d,NULL)) {
        open_input(d);
        return KL_LOGIN_WAIT;
    }
    if (!d->device_grant && has(d->companion,x,y) && (d->phone==PHONE_WEB || d->phone==PHONE_LINK)
        && d->edit<0 && !d->assist_state && d->job.pid) {
        open_portal(d,1);
        return KL_LOGIN_WAIT;
    }
    if (has(d->authorize,x,y) && d->phone && d->edit<0 && !d->assist_state && d->job.pid) {
        open_portal(d,0);
        return KL_LOGIN_WAIT;
    }
    if (d->phone && d->edit<0) {
        if (d->phone==PHONE_WEB && !d->device_grant && d->job.pid) {
            if (d->assist_state || has(d->assist,x,y)) {
                if (d->assist_state && !has(d->assist_action,x,y)) return KL_LOGIN_WAIT;
                ino_t ready=assist_ready();
                if (ready && d->assist_state==ASSIST_CONFIRM && d->assist_socket==ready)
                    return send_answer(d,"assist");
                d->assist_socket=ready;
                d->assist_state=ready?ASSIST_CONFIRM:ASSIST_OFFLINE;
                return KL_LOGIN_WAIT;
            }
            if (has(d->device,x,y)) return send_answer(d,"device");
        }
        int manual=d->phone==PHONE_WEB && !d->device_grant && has(d->cookie,x,y);
        if (!manual && !has(d->submit,x,y)) return KL_LOGIN_WAIT;
        if (!manual && d->phone!=PHONE_CODE) return send_answer(d,"confirmed");
        return edit_answer(d,manual);
    }
    if (d->edit >= 0) {
        kl_core_text_keyboard_action a = kl_core_text_keyboard_hit_with_options(&d->entry,w,h,x,y,keyboard(d));
        if (a.kind == KL_CORE_TEXT_KEYBOARD_HIDE) return back(d);
        if (a.kind != KL_CORE_TEXT_KEYBOARD_SUBMIT) {
            int changed=kl_core_text_keyboard_edit(&d->entry,a);
            if (cookie_editor(d))
                d->cookie_error=changed<0?"最多输入 512 个字符":NULL;
            else if (changed<0) d->notice="输入内容过长或无效";
            return KL_LOGIN_WAIT;
        }
        if (kl_core_text_input_confirm(&d->entry)<0) return KL_LOGIN_WAIT;
        if (d->browser.snapshot)
            return *d->entry.text ? browser_command(d,"text ",d->entry.text) : back(d);
        if (d->edit == MAX_FIELDS) return send_answer(d,d->entry.text);
        field *f=editing(d);
        erase(f->value,sizeof(f->value));
        strcpy(f->value,d->entry.text);
        return back(d);
    }
    if (d->browser.snapshot) return tap_browser(d,x,y);
    if (d->web) return tap_web(d,x,y);
    if ((d->job.pid && !waiting_form(d)) || d->reader) return KL_LOGIN_WAIT;
    if (has(d->logout,x,y)) {
        if (waiting_form(d)) {
            kl_worker_close(&d->job);
            clear_form(d);
            d->opening=0;
        }
        if (start(d,"logout",-1)) d->notice = "无法退出登录";
    } else if (d->confirm && has(d->submit,x,y)) {
        if (start(d,"open",-1)) d->notice = "无法读取表单";
        else d->confirm = 0;
    } else if (has(d->prev,x,y) && d->page) d->page--;
    else if (has(d->next,x,y) && d->page+1<d->pages) d->page++;
    else for (int i=0;i<d->count;++i) {
        field *f=d->fields+i;
        if (!has(f->cell,x,y)) continue;
        int submit=is(f,"button");
        if (is(f,"toggle")) {
            strcpy(f->value,strcmp(f->value,"true")?"true":"false");
            submit=f->trigger;
        }
        else if (is(f,"select") && f->choices) {
            int k=0;
            while (k<f->choices && strcmp(f->options[k],f->value)) ++k;
            strcpy(f->value,f->options[k<f->choices ? (k+1)%f->choices : 0]);
            submit=f->trigger;
        } else if (!submit && !is(f,"label") && !kl_core_text_input_init_with_limit(&d->entry,f->value,1024)) {
            d->edit=i;
            kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_ENGLISH);
            if (is(f,"text") && strstr(f->name,"验证码"))
                kl_core_text_input_set_mode(&d->entry,KL_CORE_TEXT_NUMBER);
        }
        if (submit && start(d,"submit",i)) d->notice="无法提交，请重试";
        break;
    }
    return KL_LOGIN_WAIT;
}

/* A throttled move might still be waiting to paint when the finger lifts.
   Leave the last visible frame in place until the final callback arrives. */
static int canvas_finishing(const kl_login *d) {
    return d->web && d->web->canvas.reply_until && !d->web->drag && !d->web->canvas.adjusting;
}

int kl_login_reading_fd(const kl_login *d) {
    return (d->portal.reading || d->portal.input) && d->portal.job.pid ? d->portal.job.output : -1;
}

int kl_login_wait(const kl_login *d) {
    int pending=d->web && d->web->canvas.reply_until;
    if (canvas_finishing(d)) return 25;
    if (d->redraw) {
        int64_t remaining=d->web && d->web->drag ? d->web->preview_at-login_ms() : 0;
        if (pending && remaining>25) return 25;
        return remaining>0?(int)remaining:0;
    }
    if (pending) return 25;
    /* Incoming chapters wake the existing input poll. A periodic wake is
       only needed to notice a changed Wi-Fi interface, or to reap on EOF. */
    if ((d->portal.reading || d->portal.input) && d->portal.job.pid) return kl_login_reading_fd(d)<0?10:3000;
    if (d->portal.review) return 1000;
    if (d->portal.active && !d->portal.error && !d->portal.reviewing) return *d->portal.address?350:60;
    if (d->browser.poll_at && d->edit<0 && !d->touched) {
        int64_t remaining=d->browser.poll_at-login_ms();
        return remaining>0?(int)remaining:0;
    }
    return d->phone || d->web ||
           d->edit >= 0 || waiting_form(d) || (!d->job.pid && !d->reader) ? 1000 : 60;
}

static int dispatch_login(kl_login *d, int w, int h, const kl_core_event *e) {
    if ((d->job.pid || d->reader) && seconds()>=d->deadline) {
        clear_web(d);
        erase(&d->entry,sizeof(d->entry));
        return KL_LOGIN_CANCEL;
    }
    if (e && d->web && d->web->drag) {
        if (e->type==KL_CORE_EV_TOUCH_MOVE || e->type==KL_CORE_EV_TOUCH_UP) {
            int before=atoi(d->web->items[d->web->drag-1].value);
            move_range(d,e->x);
            if (e->type==KL_CORE_EV_TOUCH_UP) {
                if (d->web->canvas.active) d->web->canvas.end="pointerup";
                d->web->drag=d->touched=0;
            } else if (d->web->canvas.active && atoi(d->web->items->value)!=before) {
                d->web->canvas.moved=1;
                d->web->canvas.value=atoi(d->web->items->value);
            }
            return KL_LOGIN_WAIT; /* Releasing over another row cannot submit. */
        }
        if (e->type==KL_CORE_EV_TOUCH_CANCEL || e->type==KL_CORE_EV_TOUCH_PINCH ||
            e->type==KL_CORE_EV_TOUCH_DOWN || (e->type==KL_CORE_EV_KEY && e->value==1)) {
            adjust_range(d,d->web->drag-1,d->web->original);
            if (d->web->canvas.active) {
                d->web->canvas.moved=0;
                d->web->canvas.end="pointercancel";
            }
            d->web->drag=d->touched=0;
        }
    }
    if (e && e->type==KL_CORE_EV_TOUCH_DOWN) {
        if (d->web && d->web->canvas.active) {
            web_canvas *c=&d->web->canvas;
            if (d->touched) { d->touched=0; return KL_LOGIN_WAIT; }
            if ((c->reply_until || c->end || c->dirty) && !has(d->back,e->x,e->y) &&
                !(c->adjusting && range_step(d->web->items->cell,e->x,e->y)))
                return KL_LOGIN_WAIT;
        }
        d->touched=1; d->x=e->x; d->y=e->y;
        begin_range(d,e->x,e->y);
        if (d->web && d->web->canvas.active && d->web->drag)
            return canvas_send(d,"pointerdown",atoi(d->web->items->value));
    } else if (e && e->type==KL_CORE_EV_TOUCH_UP && d->touched) {
        d->touched=0;
        if (abs((int)e->x-d->x)<30 && abs((int)e->y-d->y)<30) {
            if (!d->browser.snapshot || d->edit>=0) d->redraw=1;
            return tap(d,w,h,d->x,d->y);
        } else if (d->portal.reading && d->y>=d->back.h && abs((int)e->x-d->x)>abs((int)e->y-d->y)) {
            d->redraw=phone_chapter_turn(&d->portal.chapter,(int)e->x<d->x);
        } else if (d->browser.snapshot && d->edit<0 && has(d->browser.viewport,d->x,d->y) &&
                   abs((int)e->y-d->y)>abs((int)e->x-d->x)) {
            return browser_command(d,(int)e->y<d->y?"scroll 320":"scroll -320",NULL);
        }
    } else if (e && e->type==KL_CORE_EV_KEY && e->value==1) {
        if (!d->browser.snapshot || d->edit>=0) d->redraw=1;
        if (e->code==KEY_BACK) return back(d);
        if (d->portal.input) return KL_LOGIN_WAIT;
        if (d->portal.reading) {
            d->redraw=(e->code==KEY_PAGEUP || e->code==KEY_PAGEDOWN) &&
                      phone_chapter_turn(&d->portal.chapter,e->code==KEY_PAGEDOWN);
        } else if (d->browser.snapshot && d->edit<0) {
            if (e->code==KEY_PAGEUP) return browser_command(d,"scroll -320",NULL);
            if (e->code==KEY_PAGEDOWN) return browser_command(d,"scroll 320",NULL);
        } else if (d->web && d->edit<0) {
            if (e->code==KEY_PAGEUP && d->web->page) --d->web->page;
            if (e->code==KEY_PAGEDOWN && d->web->page+1<d->web->pages) ++d->web->page;
        } else if (d->edit<0 && (!d->job.pid || waiting_form(d))) {
            if (e->code==KEY_PAGEUP && d->page) --d->page;
            if (e->code==KEY_PAGEDOWN && d->page+1<d->pages) ++d->page;
        }
    } else if (e && (e->type==KL_CORE_EV_TOUCH_CANCEL || e->type==KL_CORE_EV_TOUCH_PINCH)) d->touched=0;
    if (d->portal.reading || d->portal.input) return poll_portal(d);
    if ((!d->job.pid && !d->reader) || d->touched) return KL_LOGIN_WAIT;
    if (d->portal.active) return poll_portal(d);
    if (d->phone || d->web || d->edit == MAX_FIELDS) return KL_LOGIN_WAIT;
    if (d->browser.poll_at) {
        if (login_ms()<d->browser.poll_at) return KL_LOGIN_WAIT;
        if (browser_command(d,"poll",NULL)!=KL_LOGIN_WAIT) return KL_LOGIN_CANCEL;
    }
    int prompt=waiting_form(d) ? 0 : challenge(d,channel(d->reader ? d->reader : &d->job));
    if (prompt && d->portal.login) {
        /* Close the form channel immediately. Only the Kindle handles the
           challenge, and the source must still confirm the final result. */
        portal_receipt(d, prompt > 0 ? "continueOnKindle" : "");
    }
    if (prompt<0 && !d->opening) return KL_LOGIN_CANCEL;
    if (prompt>0 && d->browser.poll_at && d->browser.deferred) {
        d->browser.deferred=0;
        return tap_browser(d,d->browser.tap_x,d->browser.tap_y);
    }
    if (prompt>0 || d->reader) return KL_LOGIN_WAIT;
    int ready=prompt<0 ? -1 : kl_worker_poll(&d->job);
    if (!ready) return KL_LOGIN_WAIT;
    if (d->opening) {
        clear_frame(d);
        clear_form(d);
    }
    int result=reply(d,ready>0?d->job.reply:NULL,d->job.length);
    if (d->submitted_phone==PHONE_DEVICE) {
        clear_web(d);
        d->assist_state=ASSIST_NONE;
        d->submitted_phone=PHONE_NONE;
        erase(d->host,sizeof(d->host));
    }
    if (d->opening && result==KL_LOGIN_WAIT && !d->count) d->confirm=1;
    d->opening=0;
    kl_worker_close(&d->job);
    d->redraw=1;
    return result;
}

int kl_login_event(kl_login *d, int w, int h, const kl_core_event *e) {
    int result=dispatch_login(d,w,h,e);
    /* A live callback must finish even when the finger is still down. */
    if (result==KL_LOGIN_WAIT && d->web && d->web->canvas.active)
        return canvas_poll(d);
    return result;
}

static int text(painter *p, box b, const char *value, int size, int center, int reverse) {
    int scale=p->w<p->h?p->w:p->h;
    return kl_core_font_size(p->font,kl_core_ui_text_size(scale,size)) ||
           label(p,b,value,center,reverse?255:0);
}
/* Source-defined decoration can include emoji, variation selectors and ZWJ
   sequences. Keep the original field names untouched for script lookups. */
const char *kl_source_caption(const char *name, const char *fallback) {
    size_t at=0, len=strlen(name);
    while (at<len) {
        size_t start=at;
        uint32_t cp;
        if (kl_core_utf8_next(name,len,&at,&cp)) break;
        if ((cp>=0x1f000 && cp<=0x1faff) || (cp>=0x2600 && cp<=0x27bf) ||
            (cp>=0x2b00 && cp<=0x2bff) || cp==0xfe0f || cp==0xfe0e ||
            cp==0x200d || cp==' ' || cp==0x3000) continue;
        return name+start;
    }
    return fallback;
}

static const char *display_value(const char *value, int password, char mask[65]) {
    if (!*value) return "点击输入";
    if (!password) return value;
    size_t n=0;
    for (const unsigned char *s=(const unsigned char *)value; *s && n<60; ++s) {
        if ((*s&192)!=128) { memcpy(mask+n,"•",3); n+=3; }
    }
    mask[n]=0;
    return mask;
}
// Measure first (area.h == 0), then render the same centered lines on both
// screens. Never truncate the authority or its non-default port.
static int host_lines(kl_login *d,painter *p,box area) {
    int s=p->w<p->h?p->w:p->h;
    if (kl_core_font_size(p->font,kl_core_ui_text_size(s,38))) return -1;
    int row=kl_core_font_height(p->font)+kl_core_ui_unit(s,8), height=0;
    char host[sizeof(d->host)];
    strcpy(host,d->host);
    for (char *start=host; *start; height+=row) {
        char *end=start;
        int width=0;
        while (*end) {
            int advance=kl_core_font_advance(p->font,(unsigned char)*end);
            if (advance<0) return -1;
            width+=advance;
            if (width>area.w) break;
            ++end;
        }
        if (start==end) return -1;
        if (area.h) {
            char saved=*end;
            *end=0;
            if (height+row>area.h || label(p,(box){area.x,area.y+height,area.w,row},start,1,0)) return -1;
            *end=saved;
        }
        start=end;
    }
    return height;
}
static int cookie_info(kl_login *d,painter *p,box title,int line) {
    box host={title.x,0,title.w,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0 || title.h<=host.h) return -1;
    int row=(title.h-host.h)/2;
    if (row>line) row=line;
    host.y=title.y+(title.h-host.h)/2;
    const char *hint=d->cookie_error ? d->cookie_error : "只输入一项 Cookie，格式为 name=value";
    return text(p,(box){title.x,host.y-row,title.w,row},"仅绑定本人在以下网站的会话，请勿输入密码",32,1,0) ||
           host_lines(d,p,host)<0 ||
           text(p,(box){title.x,host.y+host.h,title.w,row},hint,30,1,0);
}
/* Keep the same challenge visible while typing. Never crop or stretch it. */
static int paint_web_image(web_form *web,painter *p,box area) {
    int w=area.w, h=w*web->ih/web->iw;
    if (h>area.h) {
        h=area.h;
        w=h*web->iw/web->ih;
    }
    if (w<1 || h<1 || area.x<0 || area.y<0 ||
        area.x+area.w>p->w || area.y+area.h>p->h) return -1;
    box v={area.x+(area.w-w)/2,area.y+(area.h-h)/2,w,h};
    if (web->point || web->overlay || web->canvas.active) fill(p,(box){v.x-1,v.y-1,w+2,h+2},155);
    if (web->overlay && w<2) return -1;
    box strip=web->overlay ? overlay_geometry(web,v) : (box){0};
    for (int y=0;y<h;++y) {
        int sy=web_sample(y,web->ih,h);
        const unsigned char *row=web->pixels+sy*web->iw;
        unsigned char *dst=p->c+(v.y+y)*p->s+v.x;
        for (int x=0;x<w;++x) dst[x]=row[web_sample(x,web->iw,w)];
        for (int x=0;x<strip.w;++x) {
            const unsigned char *src=web->overlay+2*(sy*web->ow+web_sample(x,web->ow,strip.w));
            int i=strip.x-v.x+x;
            dst[i]=(src[0]*src[1]+dst[i]*(255-src[1])+127)/255;
        }
    }
    if (web->selected) {
        /* A hollow black and white ring stays visible on light or dark areas. */
        int cx=web_sample(web->px,w,web->iw), cy=web_sample(web->py,h,web->ih);
        int r=kl_core_ui_unit(p->w<p->h?p->w:p->h,19);
        int inner=r/2, mid=3*r/4;
        for (int y=-r;y<=r;++y) for (int x=-r;x<=r;++x) {
            int dist=x*x+y*y;
            if (dist>r*r || dist<inner*inner || cx+x<0 || cy+y<0 || cx+x>=w || cy+y>=h) continue;
            p->c[(v.y+cy+y)*p->s+v.x+cx+x]=dist<mid*mid ? 0 : 255;
        }
    }
    web->image=v;
    return 0;
}

static int editor(kl_login *d, painter *p, int pad, int line) {
    kl_core_text_keyboard_layout g;
    if (kl_core_text_keyboard_geometry_with_options(&d->entry,p->w,p->h,keyboard(d),&g)) return -1;
    int otp=d->edit==MAX_FIELDS && !d->browser.snapshot;
    field *f=editing(d);
    box value={pad,g.panel.y-line-pad/2,p->w-2*pad,line};
    box title={pad,line,value.w,value.y-line};
    int manual=cookie_editor(d);
    if (manual) {
        if (cookie_info(d,p,title,line)) return -1;
    } else if (d->web || d->browser.snapshot) {
        box host={title.x,0,title.w,0};
        host.h=host_lines(d,p,host);
        if (host.h<=0 || title.h<host.h+line) return -1;
        int room=title.h-host.h-line;
        int picture=d->web && d->web->pixels && room>=line/2 ? (room>2*line?2*line:room) : 0;
        host.y=title.y+(room-picture)/2;
        const char *caption=d->notice ? d->notice :
                            d->assist_state==ASSIST_ACTIVE ? "发送到电脑中选中的网页输入框" :
                            d->browser.snapshot ? "发送到网页中选中的输入框" : kl_source_caption(f->name,"请输入");
        if (host_lines(d,p,host)<0 ||
            text(p,(box){title.x,host.y+host.h,title.w,line},caption,38,1,0)) return -1;
        if (picture && paint_web_image(d->web,p,(box){title.x,host.y+host.h+line,title.w,picture})) return -1;
    } else if (d->image && title.h>0) {
        int w=title.w/2, h=w*d->ih/d->iw;
        if (h>title.h-pad/4) { h=title.h-pad/4; w=h*d->iw/d->ih; }
        for (int j=0;j<h;++j) for(int i=0;i<w;++i)
            p->c[(title.y+(title.h-h)/2+j)*p->s+(p->w-w)/2+i]=d->image[(j*d->ih/h)*d->iw+i*d->iw/w];
    } else {
        const char *caption=otp?"请输入验证码":kl_source_caption(f->name,"请输入");
        if (d->phone==PHONE_CODE)
            caption=valid_code(d->entry.text)?"请输入手机上显示的授权码":"请使用半角字符，不要输入空格";
        if (text(p,title,caption,42,1,0)) return -1;
    }
    outline(p,value,line/6,0);
    value.x+=pad/2;
    value.w-=pad;
    char mask[65];
    const char *v=display_value(d->entry.text,d->browser.snapshot || manual ||
                                d->phone==PHONE_CODE || (f && is(f,"password")),mask);
    if (kl_core_font_size(p->font,kl_core_ui_text_size(p->w<p->h?p->w:p->h,36))) return -1;
    size_t at=0,len=strlen(v);
    int width=0;
    uint32_t cp;
    while (at<len && !kl_core_utf8_next(v,len,&at,&cp)) width+=kl_core_font_advance(p->font,cp);
    at=0;
    while (at<len && width>value.w && !kl_core_utf8_next(v,len,&at,&cp)) width-=kl_core_font_advance(p->font,cp);
    return label(p,value,v+at,0,0) ||
           kl_core_text_keyboard_render_with_options(&d->entry,p->font,p->c,p->w,p->h,p->s,
                                                      d->browser.snapshot?"发送":manual?"绑定":otp?"验证":"完成",keyboard(d));
}

static int assist_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    int online=d->assist_state==ASSIST_CONFIRM;
    int s=p->w<p->h?p->w:p->h, width=s-2*pad;
    int x=(p->w-width)/2, row=line*2/3;
    box host={x+gap,0,width-2*gap,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    int height=2*line+host.h+3*row+7*gap;
    if (height>p->h-line) return -1;
    int y=line+(p->h-line-height)/2;
    const char *heading=online ? "已连接电脑" : "尚未连接电脑";
    const char *notes[3]={
        online ? "电脑会打开上方网站并显示登录页。" : "请在自己的电脑上启动辅助程序，",
        online ? "网址、输入内容和登录会话会经过电脑。" : "连接这台 Kindle 后，点下方按钮。",
        online ? "仅在信任这台电脑时继续。" : "也可返回，选择其他登录方式。"
    };
    if (text(p,(box){x,y,width,line},heading,44,1,0)) return -1;
    host.y=y+line+2*gap;
    rounded(p,(box){x,host.y-gap,width,host.h+2*gap},gap,238);
    if (host_lines(d,p,host)<0) return -1;
    y=host.y+host.h+3*gap;
    for (int i=0;i<3;++i)
        if (text(p,(box){x,y+i*row,width,row},notes[i],32,1,0)) return -1;
    d->assist_action=(box){x+width/6,y+3*row+2*gap,width*2/3,line};
    rounded(p,d->assist_action,gap,24);
    return text(p,d->assist_action,online?"在电脑上打开":"重新检查连接",34,1,1);
}

static void show_qr(painter *p,const uint8_t *qr,int y,int dot,int gap) {
    int modules=qrcodegen_getSize(qr), side=dot*(modules+8);
    // Include four blank modules on every side. Scale with integer pixels.
    int left=(p->w-side)/2;
    outline(p,(box){left-2,y-2,side+4,side+4},gap,198);
    for (int j=0;j<modules;j++) for (int i=0;i<modules;i++)
        if (qrcodegen_getModule(qr,i,j))
            fill(p,(box){left+(4+i)*dot,y+(4+j)*dot,dot,dot},0);
}

static int input_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    browser_portal *a=&d->portal;
    int w=p->w, inner=w-2*pad;
    if (a->error || !*a->address)
        return text(p,(box){pad,p->h/2-line/2,inner,line},
                    a->error?a->error:"正在开启手机登录…",32,1,0);
    int row=line*3/4, y=line+gap;
    char revision[64];
    snprintf(revision,sizeof(revision),"书源版本  %.8s",d->revision);
    if (text(p,(box){pad,y,inner,line},kl_source_caption(d->title,"书源登录"),44,1,0) ||
        text(p,(box){pad,y+line,inner,row},revision,30,1,0)) return -1;
    y+=line+row+gap;
    if (a->review) {
        int bw=inner<line*6?inner:line*6;
        y+=(p->h-y-4*row-line-2*gap)/2;
        d->approve=(box){(w-bw)/2,y+3*row+2*gap,bw,line};
        rounded(p,d->approve,gap,24);
        return text(p,(box){pad,y,inner,row},"账号与密码已填入",38,1,0) ||
               text(p,(box){pad,y+row,inner,row},"确认后由 Kindle 向此书源登录",32,1,0) ||
               text(p,(box){pad,y+2*row,inner,row},"请只登录信任的书源，返回可清空",30,1,0) ||
               text(p,d->approve,"确认登录",34,1,1) ||
               text(p,(box){pad,d->approve.y+line+gap,inner,row},"登录成功后无需手机在线",30,1,0);
    }
    if (a->connected) {
        y+=(p->h-y-3*row)/2;
        return text(p,(box){pad,y,inner,row},"手机已连接",38,1,0) ||
               text(p,(box){pad,y+row,inner,row},"请在手机上核对书源并填写账号",32,1,0) ||
               text(p,(box){pad,y+2*row,inner,row},a->job.interactive?"在手机上提交后，此处将自动登录":"填好后，回到这里确认登录",30,1,0);
    }
    int available=p->h-y-3*row-3*gap;
    if (available>inner*2/3) available=inner*2/3;
    int modules=qrcodegen_getSize(a->qr)+8, dot=available/modules;
    if (dot<1) return -1;
    y+=(p->h-y-modules*dot-3*row-3*gap)/2;
    show_qr(p,a->qr,y,dot,gap);
    y+=modules*dot+2*gap;
    return text(p,(box){pad,y,inner,row},"用安卓端书源助手扫码",36,1,0) ||
           text(p,(box){pad,y+row,inner,row},"两台设备请连接同一可信 Wi-Fi",30,1,0) ||
           text(p,(box){pad,y+2*row,inner,row},a->job.interactive?"扫码后可登录此书源，请勿分享配对码":"请勿分享配对码",28,1,0);
}

static int offers_shelf(const kl_login *d) {
    return *d->approved_revision && (!strcmp(d->host,"fanqienovel.com") || !strcmp(d->host,"www.fanqienovel.com"));
}

static int reading_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    browser_portal *a=&d->portal;
    int s=p->w<p->h?p->w:p->h, inner=p->w-2*pad;
    if (a->error || !*a->address)
        return text(p,(box){pad,p->h/2-line/2,inner,line},
                    a->error?a->error:"正在开启手机伴读…",32,1,0);
    if (a->reviewing) {
        int y=line+gap,row=line*4/5;
        int side=inner/3,digits=inner/5;
        char summary[96];
        snprintf(summary,sizeof(summary),"已同步 %d 本  ·  保留原记录 %d 本  ·  未同步 %d 本",
                 a->updated,a->kept,a->selected-a->kept-a->updated);
        a->more=d->approve=(box){0};
        const char *hint=a->importing?"正在用本机书源核对书目和正文…":
            a->completed?summary:"从章首接着读，保留同章或更靠后的本机进度";
        if (text(p,(box){pad,y,inner,line},hint,30,1,0)) return -1;
        y+=line+gap;
        fill(p,(box){pad,y,inner,row},239);
        if (text(p,(box){pad+gap,y,inner-side-digits-gap,row},"书名",28,0,0) ||
            text(p,(box){pad+inner-side-digits,y,digits,row},"书号尾号",28,1,0) ||
            text(p,(box){pad+inner-side,y,side,row},a->completed?"同步结果":"同步内容",28,1,0)) return -1;
        y+=row;
        a->limit=(p->h-y-line-2*gap)/row;
        if (a->limit<1) a->limit=1;
        for (int i=a->first;i<a->selected && i<a->first+a->limit;++i,y+=row) {
            if (text(p,(box){pad+gap,y,inner-side-digits-2*gap,row},a->titles[i],32,0,0) ||
                text(p,(box){pad+inner-side-digits,y,digits,row},a->suffixes[i],28,1,0) ||
                text(p,(box){pad+inner-side,y,side,row},a->results[i],28,1,0)) return -1;
            fill(p,(box){pad,y+row,inner,1},205);
        }
        if (a->importing) return 0;
        int split=a->limit<a->selected, bottom=p->h-line-gap;
        if (split) {
            a->more=(box){pad,bottom,inner/3,line};
            rounded(p,a->more,gap,235);
            if (text(p,a->more,a->first+a->limit<a->selected?"下一页":"回到首页",30,1,0)) return -1;
        }
        int offset=split?inner/3+gap:0;
        d->approve=(box){pad+offset,bottom,inner-offset,line};
        rounded(p,d->approve,gap,24);
        return text(p,d->approve,a->completed?"查看书架":"同步到书架",32,1,1);
    }
    if (a->chapter.body) {
        phone_chapter *c=&a->chapter;
        box body={pad,line+gap,inner,p->h-2*(line+gap)};
        if (phone_chapter_paint(c,p,body,s)) return -1;
        char pages[48];
        snprintf(pages,sizeof(pages),"%zu / %zu 页",c->page+1,c->layout.page_count);
        int y=p->h-line, side=inner/3;
        fill(p,(box){pad,y,inner,1},205);
        return text(p,(box){pad,y,side,line},c->page?"‹ 上一页":"手机伴读",30,0,0) ||
               text(p,(box){pad+side,y,side,line},pages,30,1,0) ||
               text(p,(box){p->w-pad-side,y,side,line},
                    c->page+1==c->layout.page_count?"在手机发送下一章":"下一页 ›",30,1,0);
    }
    box host={pad,0,inner,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    int row=line*3/4, modules=a->connected ? 0 : qrcodegen_getSize(a->qr)+8;
    int available=p->h-line-4*row-host.h-4*gap;
    if (available>s*2/3) available=s*2/3;
    int dot=modules ? available/modules : 0, side=dot*modules;
    if (modules && dot<1) return -1;
    int y=line+(p->h-line-4*row-host.h-side-4*gap)/2;
    if (text(p,(box){pad,y,inner,row},a->connected?"手机已连接":"用安卓端书源助手扫码",36,1,0)) return -1;
    host.y=y+row;
    if (host_lines(d,p,host)<0) return -1;
    y=host.y+host.h+2*gap;
    if (modules) show_qr(p,a->qr,y,dot,gap);
    y+=side+2*gap;
    const char *hint=offers_shelf(d)?
        (a->connected?"点「同步书目」或预览本章":"同步书目后，本机独立取可读章节"):
        (a->connected?"预览本章并确认发送":"伴读期间请保持手机应用在前台");
    return text(p,(box){pad,y,inner,row},a->connected?"在手机完成登录，打开要读的章节":"请让两台设备连接同一可信 Wi-Fi",32,1,0) ||
           text(p,(box){pad,y+row,inner,row},hint,30,1,0) ||
           text(p,(box){pad,y+2*row,inner,row},"网页登录状态留在手机",28,1,0);
}

static int portal_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    browser_portal *a=&d->portal;
    int inner=p->w-2*pad;
    if (a->error || !*a->address)
        return text(p,(box){pad,p->h/2-line/2,inner,line},
                    a->error?a->error:"正在开启临时授权页…",32,1,0);
    int s=p->w<p->h?p->w:p->h, row=line*3/4;
    box host={pad,0,inner,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    int modules=qrcodegen_getSize(a->qr)+8;
    int fixed=host.h+4*row+line+6*gap, side=p->h-line-fixed;
    if (side>s*3/5) side=s*3/5;
    int dot=side/modules;
    if (dot<1) return -1;
    side=dot*modules;
    int y=line+(p->h-line-fixed-side)/2;
    if (text(p,(box){pad,y,inner,row},"请核对授权网站",30,1,0)) return -1;
    host.y=y+row;
    if (host_lines(d,p,host)<0) return -1;
    y=host.y+host.h+gap;
    show_qr(p,a->qr,y,dot,gap);
    y+=side+gap;
    if (text(p,(box){pad,y,inner,row},"同一 Wi-Fi 下用安卓助手扫码，或用浏览器打开",30,1,0) ||
        text(p,(box){pad,y+row,inner,row},a->address,36,1,0)) return -1;
    y+=2*row+gap;
    char pin[40];
    snprintf(pin,sizeof(pin),"访问码   %.4s  %.4s",a->pin,a->pin+4);
    box code={(p->w-s*3/5)/2,y,s*3/5,line};
    rounded(p,code,gap,235);
    return text(p,code,pin,40,1,0) ||
           text(p,(box){pad,y+line+gap,inner,row},"仅限可信网络，返回后授权页即关闭",28,1,0);
}

static int phone_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    if (d->assist_state) return assist_screen(d,p,pad,line,gap);
    int s=p->w<p->h?p->w:p->h, inner=p->w-2*pad;
    box host={pad,0,inner,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    int modules=qrcodegen_getSize(d->qr);
    int device=d->phone==PHONE_WEB && !d->device_grant && d->job.pid;
    int fixed=3*line+host.h+4*gap+(device ? line+gap : 0);
    int side=p->h-line-fixed;
    if (side>inner) side=inner;
    if (side>s*3/4) side=s*3/4;
    int dot=side/(modules+8);
    if (dot<1) return -1;
    side=dot*(modules+8);
    int y=line+(p->h-line-fixed-side)/2+gap;
    // Availability hint only. The worker verifies the launcher and the
    // launcher checks isolation and memory before opening any dynamic page.
    int forms_only=device && (access("/var/run/kindle-legado-browser/launch",X_OK) ||
                              access("/proc/self/ns/user",F_OK));
    int script_form=forms_only && !access("/var/run/kindle-legado-browser/form-js",X_OK)
                                && access("/var/run/kindle-legado-browser/launch",X_OK);
    if (text(p,(box){pad,y,inner,line},device?"登录前请核对网站域名":"扫码前请核对网站域名",30,1,0)) return -1;
    host.y=y+line;
    if (host_lines(d,p,host)<0) return -1;
    y=host.y+host.h+gap;
    show_qr(p,d->qr,y,dot,gap);
    y+=side;
    const char *hint=d->device_grant ? "手机扫码授权一次，Kindle 即可独立阅读" :
                     offers_shelf(d) ? "点「手机同步」配对并选书，登录留在手机" :
                     d->phone==PHONE_LINK ? "在手机上打开网页，登录状态不会同步" :
                     d->phone==PHONE_SCAN ? "用对应的手机应用扫码，在手机上确认登录" :
                     d->phone==PHONE_CODE ? "用手机扫码授权，获取授权码" :
                     forms_only && !script_form ? "复杂网页可用手机伴读，登录状态留在手机" :
                     forms_only ? "本机支持表单登录，复杂网页可能打不开" :
                     device ? "网站不支持扫码授权时，请在本机登录" :
                     "扫码后检查授权，或手动绑定本站会话";
    const char *button=d->phone==PHONE_LINK ? "完成" : d->phone==PHONE_CODE ? "输入授权码" :
                       d->phone==PHONE_SCAN ? "已在手机确认" : "检查授权结果";
    int button_width=s*2/3;
    d->device=d->assist=d->cookie=d->companion=(box){0};
    d->submit=(box){(p->w-button_width)/2,y+line+gap,button_width,line};
    if (d->phone==PHONE_WEB && !d->device_grant) {
        int span=inner<s?inner:s, width=(span-gap)/2;
        d->submit.x=(p->w-span)/2;
        d->submit.w=width;
        if (device) {
            int third=(span-2*gap)/3;
            d->device=(box){d->submit.x,d->submit.y,third,line};
            d->assist=(box){d->device.x+third+gap,d->device.y,third,line};
            d->companion=(box){d->assist.x+third+gap,d->device.y,span-2*(third+gap),line};
            d->submit.y+=line+gap;
            rounded(p,d->device,gap,235);
            rounded(p,d->assist,gap,235);
            rounded(p,d->companion,gap,offers_shelf(d)?24:235);
            if (text(p,d->device,"本机登录",32,1,0) ||
                text(p,d->assist,"电脑辅助",32,1,0) ||
                text(p,d->companion,offers_shelf(d)?"手机同步":"手机伴读",32,1,offers_shelf(d))) return -1;
        }
        d->cookie=(box){d->submit.x+width+gap,d->submit.y,width,line};
        rounded(p,d->cookie,gap,235);
        if (text(p,d->cookie,"输入 Cookie",32,1,0)) return -1;
    } else if (d->phone==PHONE_LINK && d->job.pid) {
        d->submit.w=(button_width-gap)/2;
        d->companion=(box){d->submit.x+d->submit.w+gap,d->submit.y,d->submit.w,line};
        rounded(p,d->companion,gap,235);
        if (text(p,d->companion,offers_shelf(d)?"手机同步":"手机伴读",32,1,0)) return -1;
    }
    rounded(p,d->submit,gap,device?235:24);
    return text(p,(box){pad,y,inner,line},hint,32,1,0) || text(p,d->submit,button,device?32:34,1,!device);
}

static int range_row(painter *p,const field *item,web_range r) {
    range_layout g=range_geometry(item->cell);
    if (g.span<=0) return -1;
    int x=g.left+range_position(item,r,g.span);
    int side=g.rail.h, y=g.rail.y+side/2, radius=side/5, thick=side/12;
    fill(p,(box){g.left,y-thick/2,g.span,thick},205);
    fill(p,(box){g.left,y-thick/2,x-g.left,thick},0);
    outline(p,(box){x-radius,y-radius,radius*2,radius*2},radius,0);
    rounded(p,g.minus,side/2,235);
    rounded(p,g.plus,side/2,235);
    return text(p,g.name,kl_source_caption(item->name,"滑块"),32,0,0) ||
           text(p,g.minus,"−",36,1,0) || text(p,g.plus,"+",36,1,0) ||
           text(p,g.value,item->value,30,1,0);
}

static int input_row(painter *p,field *item,int gap) {
    box cell=item->cell;
    if (is(item,"toggle")) {
        int scale=p->w<p->h?p->w:p->h;
        box track=kl_switch_box(cell,scale);
        kl_draw_switch(p,track,!strcmp(item->value,"true"));
        cell.w-=track.w+gap;
        return text(p,cell,kl_source_caption(item->name,"开关"),32,0,0);
    }
    int left=cell.w*2/5;
    box caption={cell.x,cell.y,is(item,"label")?cell.w:left-gap,cell.h};
    if (text(p,caption,kl_source_caption(item->name,"输入"),32,0,0)) return -1;
    if (is(item,"label")) return 0;
    box value={cell.x+left,cell.y,cell.w-left,cell.h};
    outline(p,value,gap,170);
    value.x+=gap;
    value.w-=2*gap;
    char mask[65];
    const char *display=display_value(item->value,is(item,"password"),mask);
    return text(p,value,display,31,0,0);
}

static int navigation(painter *p,int pad,int line,int side,int page,int pages,box *prev,box *next) {
    *prev=*next=(box){0};
    if (pages<=1) return 0;
    if (page) *prev=(box){pad,p->h-line,side,line};
    if (page+1<pages) *next=(box){p->w-pad-side,p->h-line,side,line};
    char number[32];
    snprintf(number,sizeof(number),"%d / %d",page+1,pages);
    return (prev->w && text(p,*prev,"‹ 上一页",32,1,0)) ||
           text(p,(box){p->w/3,p->h-line,p->w/3,line},number,30,1,0) ||
           (next->w && text(p,*next,"下一页 ›",32,1,0));
}

static int web_screen(kl_login *d,painter *p,int pad,int line,int gap,int side) {
    int width=p->w-2*pad;
    if (width>p->h) width=p->h;
    int x=(p->w-width)/2;
    if (d->direct_web && !*d->host && !d->web)
        return text(p,(box){x,(p->h-line)/2,width,line},"正在打开授权页…",34,1,0);
    box host={x+gap,line+3*gap,width-2*gap,0};
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    rounded(p,(box){x,host.y-gap,width,host.h+2*gap},gap,238);
    if (host_lines(d,p,host)<0) return -1;
    web_form *web=d->web;
    if (!web) return text(p,(box){x,(p->h-line)/2,width,line},d->notice,34,1,0);
    int top=host.y+host.h+3*gap, pitch=line+gap;
    int picture=web->pixels ? 2*line : 0;
    if (web->point || web->overlay || web->canvas.active) {
        int room=p->h-3*line-top-web->count*pitch;
        int fit=width*web->ih/web->iw+gap;
        if (room>fit) room=fit;
        if (room>picture) picture=room;
    }
    int rows=(p->h-3*line-top-picture)/pitch;
    if (rows<1) return -1;
    web->pages=(web->count+rows-1)/rows;
    if (web->page>=web->pages) web->page=web->pages-1;
    if (web->count<rows) top+=(rows-web->count)*pitch/4;
    const char *title=kl_source_caption(web->title,"网页登录");
    const char *hint=d->notice ? d->notice :
        (web->overlay || web->canvas.active) ? "拖动图片或滑杆，用加减微调，再点下方按钮确认" :
        web->point ? (web->selected ? "已选中，再次点图可更改位置" : "请先点选图片中的位置，再确认提交") :
        "仅向上方网站提交，登录状态只保存在本机";
    if (text(p,(box){x,top,width,line},title,44,0,0) ||
        text(p,(box){x,top+line,width,line*2/3},hint,30,0,0)) return -1;
    if (picture) {
        if (paint_web_image(web,p,(box){x,top+2*line-gap,width,picture-gap})) return -1;
        top+=picture;
    }
    top+=2*line;
    for (int i=0;i<web->count;++i) {
        field *item=web->items+i;
        item->cell=(box){0};
        if (i/rows!=web->page) continue;
        item->cell=(box){x,top+i%rows*pitch,width,line};
        if (web_action(item)) {
            int primary=is(item,"submit") || (is(item,"image") && web->selected);
            if (web->canvas.active && (web->drag || web->canvas.reply_until)) primary=0;
            rounded(p,item->cell,gap,primary?24:235);
            if (text(p,item->cell,kl_source_caption(item->name,primary?"提交":"打开"),34,1,primary)) return -1;
        } else if (is(item,"range")) {
            if (range_row(p,item,web->ranges[i])) return -1;
        } else if (input_row(p,item,gap)) return -1;
    }
    return navigation(p,pad,line,side,web->page,web->pages,&web->prev,&web->next);
}

static int browser_screen(kl_login *d,painter *p,int pad,int line,int gap) {
    web_browser *browser=&d->browser;
    box host={d->back.x+d->back.w,0,p->w-pad-d->back.x-d->back.w,0};
    int assist=d->assist_state==ASSIST_ACTIVE;
    if (assist) host.w-=d->back.w;
    host.h=host_lines(d,p,host);
    if (host.h<=0) return -1;
    int top=host.h+gap>line ? host.h+gap : line;
    host.y=(top-host.h)/2;
    if (kl_menu_heading(p,p->w<p->h?p->w:p->h,d->back,NULL,KL_MENU_BACK) || host_lines(d,p,host)<0) return -1;
    if (assist) {
        box mark={host.x+host.w,gap,d->back.w,line-2*gap};
        rounded(p,mark,gap,235);
        if (text(p,mark,"电脑辅助",30,1,0)) return -1;
    }
    fill(p,(box){0,top,p->w,1},195);
    if (browser->loading)
        return text(p,(box){pad,(p->h-line)/2,p->w-2*pad,line},"正在加载登录页…",34,1,0);
    int bottom=p->h-line-gap;
    const char *captions[]={"上滑","下滑","输入","已登录"};
    int width=(p->w-2*pad-3*gap)/4;
    for (int i=0;i<4;++i) {
        box cell={pad+i*(width+gap),bottom,width,line};
        browser->buttons[i]=cell;
        int primary=i==3 && browser->interacted;
        rounded(p,cell,gap,primary?24:i>=2 && !browser->interacted?255:235);
        if (text(p,cell,captions[i],32,1,primary)) return -1;
    }
    // 600 x 720, scaled by the same ratio on both axes. The touch transform
    // uses exactly the source pixel sampled at the centre of each screen pixel.
    int unit=(bottom-top-2*gap)/6;
    if (unit>p->w/5) unit=p->w/5;
    if (unit<=0) return -1;
    box v={(p->w-5*unit)/2,(top+bottom-6*unit)/2,5*unit,6*unit};
    browser->viewport=v;
    const unsigned char *pixels=browser->snapshot+8;
    uint16_t columns[v.w];
    for (int x=0; x<v.w; ++x) columns[x]=(uint16_t)((2*x+1)*WEB_WIDTH/(2*v.w));
    for (int y=0; y<v.h; ++y) {
        const unsigned char *row=pixels+((2*y+1)*WEB_HEIGHT/(2*v.h))*WEB_WIDTH;
        unsigned char *dest=p->c+(y+v.y)*p->s+v.x;
        for (int x=0; x<v.w; ++x) dest[x]=row[columns[x]];
    }
    return 0;
}

static int draw(kl_login *d,painter *p) {
    int w=p->w,h=p->h,s=w<h?w:h;
    int pad=kl_core_ui_unit(s,48), line=kl_core_ui_unit(s,96), gap=kl_core_ui_unit(s,16);
    fill(p,(box){0,0,w,h},255);
    int side=kl_core_ui_unit(s,204);
    d->back=kl_menu_back_box(s,0,line);
    d->logout=(box){0};
    d->phone_input=d->approve=(box){0};
    if (d->portal.input) {
        if (kl_menu_heading(p,s,d->back,"手机登录",KL_MENU_BACK)) return -1;
        fill(p,(box){0,line,w,1},195);
        return input_screen(d,p,pad,line,gap);
    }
    if (d->portal.reading) {
        const char *heading=d->portal.reviewing?"同步书目":d->portal.chapter.body?d->portal.chapter.title:
            offers_shelf(d)?"手机同步":"手机伴读";
        if (kl_menu_heading(p,s,d->back,heading,d->portal.connected?"断开连接":KL_MENU_BACK)) return -1;
        fill(p,(box){0,line,w,1},195);
        return reading_screen(d,p,pad,line,gap);
    }
    if (d->browser.snapshot && d->edit<0) return browser_screen(d,p,pad,line,gap);
    const char *title=d->portal.active ? "辅助授权" :
                      d->phone && d->device_grant ? "设备授权" :
                      cookie_editor(d) ? "输入 Cookie" :
                      d->assist_state ? "电脑辅助" :
                      d->submitted_phone==PHONE_DEVICE || d->phone==PHONE_WEB ? "网页登录" :
                      d->phone==PHONE_LINK ? "手机网页" : d->phone==PHONE_SCAN ? "扫码登录" :
                      d->phone ? "手机授权" :
                      d->edit==MAX_FIELDS && d->phone_form==INPUT_SUBMITTED ? kl_source_caption(d->title,"书源验证") :
                      d->edit==MAX_FIELDS ? "书源验证" : "书源登录";
    if (kl_menu_heading(p,s,d->back,title,KL_MENU_BACK)) return -1;
    fill(p,(box){0,line,w,1},195);
    if (d->edit>=0) return editor(d,p,pad,line);
    d->authorize=(box){0};
    if (d->portal.active) return portal_screen(d,p,pad,line,gap);
    if (d->phone && d->phone!=PHONE_LINK && d->job.pid && !d->assist_state) {
        d->authorize=(box){w-pad-side,gap,side,line-2*gap};
        rounded(p,d->authorize,gap,235);
        if (text(p,d->authorize,d->device_grant?"安卓助手":"辅助授权",30,1,0)) return -1;
    }
    if (d->phone) return phone_screen(d,p,pad,line,gap);
    if (d->submitted_phone==PHONE_DEVICE) return web_screen(d,p,pad,line,gap,side);
    if (d->signed_in) {
        d->logout=(box){w-side-pad,0,side,line};
        if (text(p,d->logout,"退出登录",30,1,0)) return -1;
    }
    int inner=w-2*pad;
    int title_width=inner;
    if (account_fields(d,NULL)) {
        d->phone_input=(box){w-pad-side,line+gap,side,line};
        rounded(p,d->phone_input,gap,235);
        if (text(p,d->phone_input,"手机登录",32,1,0)) return -1;
        title_width-=side+gap;
    }
    if (text(p,(box){pad,line+gap,title_width,line},kl_source_caption(d->title,"书源登录"),44,0,0)) return -1;
    int top=2*line+gap;
    char hint[192];
    snprintf(hint,sizeof(hint),"%s%s",d->signed_in && !d->unverified && !d->device_grant?"已登录  ·  ":"",d->notice?d->notice:"");
    if (text(p,(box){pad,top,inner,line*2/3},hint,30,0,0)) return -1;
    top+=line;
    if (d->confirm) {
        d->submit=(box){pad,top+line,inner,line};
        rounded(p,d->submit,gap,24);
        const char *hint=d->direct_web ? "请核对授权站网址后再确认" :
                         d->web_only ? "请用手机扫描二维码打开第三方网页" : "登录表单和操作由第三方书源提供";
        return text(p,(box){pad,top,inner,line},hint,32,0,0) ||
               text(p,d->submit,d->direct_web?"打开授权网页":d->web_only?"显示网页二维码":"打开登录表单",34,1,1);
    }
    int pitch=line+gap, rows=(h-line-top)/pitch;
    if (rows<1) return -1;
    int row=0, first=1;
    for (int i=0;i<d->count;++i) {
        field *f=d->fields+i;
        int button=is(f,"button");
        int pair=button && i+1<d->count && is(f+1,"button");
        int width=pair?(inner-gap)/2:inner;
        for (int k=0;k<=pair;++k) {
            field *item=f+k;
            item->cell=(box){0};
            if (row/rows!=d->page) continue;
            box cell={pad+k*(width+gap),top+(row%rows)*pitch,width,line};
            item->cell=cell;
            if (button) {
                int primary=first && !k && !d->signed_in;
                rounded(p,cell,gap,primary?24:235);
                if (text(p,cell,kl_source_caption(item->name,"操作"),32,1,primary)) return -1;
            } else if (input_row(p,item,gap)) return -1;
        }
        if (button) first=0;
        row++;
        i+=pair;
    }
    d->pages=(row+rows-1)/rows;
    return navigation(p,pad,line,side,d->page,d->pages,&d->prev,&d->next);
}

int kl_login_paint(kl_login *d, kl_core_eink *display, kl_core_font *font) {
    if (!d->redraw || canvas_finishing(d)) return 0;
    if (d->web && d->web->drag) {
        /* Merge moves on slow e-ink displays. */
        int64_t now=login_ms();
        if (now<d->web->preview_at) return 0;
        d->web->preview_at=now+90;
    }
    d->redraw=0;
    painter p={kl_core_eink_draw_page(display),display->xres,display->yres,(int)display->line_length,font};
    unsigned original=kl_core_font_current_size(font);
    int failed=!p.c || draw(d,&p);
    failed=kl_core_font_size(font,original) || failed ||
           kl_core_eink_present(display,KL_CORE_EINK_UI | (d->edit>=0?KL_CORE_EINK_TEXT_ENTRY:0),0);
    if (!failed && d->web) {
        d->web->canvas.dirty=0;
        if (!d->web->canvas.reply_until) d->web->canvas.adjusting=0;
    }
    return failed;
}
