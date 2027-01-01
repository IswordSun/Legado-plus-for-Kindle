// Private settings screen, included by library_tools.h.
#include "runtime.h"
#include "vendor/qrcodegen.h"

#define KL_PROJECT_PATH "github.com/IswordSun/Legado-plus-for-Kindle"

static int project_draw(painter *p, geometry g) {
    if (draw_link_header(p,g,arrange_link(g),"项目仓库与问题反馈")) return -1;
    int line = kl_core_ui_unit(g.width,72);
    kl_core_ui_box address = {0,g.header+line/2,g.width,line};
    kl_core_ui_box hint = {0,g.height-2*line,g.width,line};
    if (kl_core_font_size(p->font,kl_core_ui_text_size(g.width,30)) ||
        label(p,address,KL_PROJECT_PATH,1,0) ||
        label(p,hint,"用手机扫码查看或提交问题",1,0)) return -1;
    uint8_t work[qrcodegen_BUFFER_LEN_FOR_VERSION(6)], qr[sizeof(work)];
    if (!qrcodegen_encodeText("https://" KL_PROJECT_PATH "/issues",work,qr,
                             qrcodegen_Ecc_MEDIUM,1,6,qrcodegen_Mask_AUTO,true)) return -1;
    int modules = qrcodegen_getSize(qr), top = address.y + line;
    int height = hint.y - top, width = g.width * 3 / 5;
    int dot = (width < height ? width : height) / (modules + 8);
    if (dot < 1) return -1;
    int x = (g.width - modules * dot) / 2, y = top + (height - modules * dot) / 2;
    for (int j = 0; j < modules; j++) for (int i = 0; i < modules; i++)
        if (qrcodegen_getModule(qr,i,j))
            rounded(p,(kl_core_ui_box){x+i*dot,y+j*dot,dot,dot},0,0);
    return 0;
}

// Keep the existing action hit target. Share the space above it between the
// identity, status, version rows and hint, including on 800 x 600 displays.
typedef struct {
    kl_core_ui_box title, byline, headline, details[3], hint, action;
} upgrade_panel;

static upgrade_panel arrange_upgrade(geometry g) {
    upgrade_panel panel = {.action = tool_row(g, 5)};
    int gap = kl_core_ui_unit(g.width, 10);
    int step = (panel.action.y - g.header) / 7;
    int middle = g.header + step, line = kl_core_ui_unit(g.width, 52);
    panel.title = (kl_core_ui_box){0, middle - line, g.width, line};
    panel.byline = (kl_core_ui_box){0, middle, g.width, line};
    panel.headline = (kl_core_ui_box){panel.action.x, g.header + 2*step, panel.action.w, step};
    for (int i = 0; i < 3; ++i)
        panel.details[i] = (kl_core_ui_box){panel.action.x, g.header + (3+i)*step, panel.action.w, step-gap};
    panel.hint = (kl_core_ui_box){panel.action.x, panel.action.y-step, panel.action.w, step};
    return panel;
}

static const char upgrade_credit[] = "开发者", upgrade_author[] = "Isword先生";
typedef struct { kl_core_ui_box credit, avatar, author; } upgrade_byline;

static int upgrade_text_width(kl_core_font *font, const char *text) {
    int width = 0;
    for (size_t at = 0, length = strlen(text); at < length;) {
        uint32_t cp;
        if (kl_core_utf8_next(text,length,&at,&cp)) return -1;
        int advance = kl_core_font_advance(font,cp);
        if (advance < 0) return -1;
        width += advance;
    }
    return width;
}

static upgrade_byline arrange_byline(kl_core_font *font, kl_core_ui_box row, int avatar) {
    int left = upgrade_text_width(font,upgrade_credit), right = upgrade_text_width(font,upgrade_author);
    int gap = kl_core_ui_unit(row.w,12);
    int size = avatar ? (int)(kl_core_ui_text_size(row.w,30)*7+2)/5 : 0;
    int total = left + gap + (size ? size + gap : 0) + right;
    int x = row.x + (row.w-total)/2;
    return (upgrade_byline){
        .credit = {x,row.y,left,row.h},
        .avatar = {x+left+gap,row.y+(row.h-size)/2,size,size},
        .author = {x+total-right,row.y,right,row.h}
    };
}

static int upgrade_avatar(painter *p, kl_core_ui_box b) {
    // Progress repaints must not repeatedly open and decode a PNG on flash.
    static unsigned char pixels[42 * 42];
    static int cached;
    if (b.w <= 0 || b.w > 42 || b.w != b.h || b.x < 0 || b.y < 0 ||
        b.x + b.w > p->w || b.y + b.h > p->h) return 0;
    if (cached != b.w) {
        const char *path = KL_CORE_APP_ROOT "/assets/developer-avatar.png";
        int w, h, channels;
        if (!stbi_info(path, &w, &h, &channels) || w != 360 || h != 360) return 0;
        stbi_uc *image = stbi_load(path, &w, &h, &channels, 2);
        if (!image) return 0;
        // Composite on white before area sampling so the tiny portrait keeps its glasses.
        for (int i = 0; i < w*h; ++i)
            image[i] = (image[2*i]*image[2*i+1] + 255*(255-image[2*i+1]) + 127)/255;
        for (int y = 0; y < b.h; ++y)
            for (int x = 0; x < b.w; ++x)
                pixels[y*b.w+x] = kl_core_ui_icon_alpha(image,w,h,x,y,b.w,b.h);
        stbi_image_free(image);
        cached = b.w;
    }
    for (int y = 0; y < b.h; ++y)
        memcpy(p->c + (size_t)(b.y+y)*p->s + b.x, pixels + y*b.w, (size_t)b.w);
    return 1;
}

static void upgrade_request(library *ui, int install) {
    library_tools *t = &ui->tools;
    char request[96] = "{\"op\":\"app_update\"}";
    if (install) {
        snprintf(request, sizeof(request), "{\"op\":\"app_update\",\"install\":\"%s\"}", t->upgrade.version);
    } else {
        memset(&t->upgrade, 0, sizeof(t->upgrade));
    }
    t->page = APP_UPGRADE;
    t->upgrade.progress = -1;
    t->upgrade.downloading = install;
    t->upgrade.status[0] = 0;
    tool_request(ui, JOB_UPGRADE, NULL, request);
}

static int upgrade_draw(painter *p, geometry g, library *ui) {
    const library_tools *t = &ui->tools;
    const char *state = t->upgrade.status;
    const char *headline = "检查未完成", *action = "重新检查", *hint = "请稍后重试";
    char size[32], version[80] = "", progress[64];
    int busy = ui->pending == TOOL_JOB;
    int percent = t->upgrade.progress;
    if (busy) {
        headline = "正在检查新版本";
        hint = "连接失败会自动切换线路";
        action = "取消检查";
        if (t->upgrade.downloading) {
            action = "取消下载";
            headline = "正在连接下载线路";
            if (percent >= 0) {
                snprintf(progress, sizeof(progress), "正在下载  %d%%", percent);
                headline = percent == 100 ? "正在校验并准备安装" : progress;
            }
        }
    } else if (!strcmp(state, "available")) {
        headline = "发现新版本";
        action = "下载更新";
        hint = "下次启动时安装，保留书籍和阅读记录";
    } else if (!strcmp(state, "current")) {
        headline = "已是最新版本";
        action = "再次检查";
        hint = "仅在打开本页时检查更新";
    } else if (!strcmp(state, "ready")) {
        headline = "更新已就绪";
        action = "退出应用";
        hint = "退出后重新打开即可安装，也可以继续阅读";
    } else if (!strcmp(state, "network")) {
        headline = "无法连接更新服务";
        hint = "请检查 Wi-Fi 和设备时间后重试";
    } else if (!strcmp(state, "space")) {
        headline = "存储空间不足";
        hint = "请腾出空间后重试，原版本仍可使用";
    } else if (!strcmp(state, "storage")) {
        headline = "无法保存更新";
        hint = "写入失败，请重试或手动升级";
    } else if (!strcmp(state, "invalid")) {
        headline = "更新校验失败";
        hint = "未安装，请稍后重试或手动升级";
    } else if (!strcmp(state, "unknown")) {
        headline = "无法识别当前版本";
        hint = "请使用正式版安装包手动升级";
    }
    upgrade_panel panel = arrange_upgrade(g);
    if (draw_link_header(p,g,arrange_link(g),"在线升级") ||
        kl_core_font_size(p->font,kl_core_ui_text_size(p->w,46)) ||
        label(p,panel.title,"开源阅读plus",1,0) ||
        kl_core_font_size(p->font,kl_core_ui_text_size(p->w,30))) return -1;
    upgrade_byline byline = arrange_byline(p->font,panel.byline,1);
    if (!upgrade_avatar(p,byline.avatar)) byline = arrange_byline(p->font,panel.byline,0);
    if (label(p,byline.credit,upgrade_credit,0,0) ||
        label(p,byline.author,upgrade_author,0,0) ||
        kl_core_font_size(p->font,kl_core_ui_text_size(p->w,42)) ||
        label(p,panel.headline,headline,1,0) ||
        kl_core_font_size(p->font,kl_core_ui_text_size(p->w,30))) return -1;
    if (t->upgrade.current[0] && app_row(p,panel.details[0],"当前版本",t->upgrade.current,0)) return -1;
    if (t->upgrade.version[0] && strcmp(state,"current")) {
        if (t->upgrade.bytes > 0) {
            format_bytes(size,t->upgrade.bytes);
            snprintf(version,sizeof(version),"%s  ·  %s",t->upgrade.version,size);
        } else snprintf(version,sizeof(version),"%s",t->upgrade.version);
        if (app_row(p,panel.details[1],"新版本",version,0)) return -1;
    }
    if (busy && t->upgrade.downloading) {
        kl_core_ui_box track = panel.details[2];
        int h = kl_core_ui_unit(g.width,14);
        track.y += (track.h-h)/2;
        track.h = h;
        rounded(p,track,h/2,224);
        if (percent > 0) {
            track.w = track.w * percent / 100;
            rounded(p,track,track.w < h ? track.w/2 : h/2,0);
        }
    } else if (t->upgrade.route[0]) {
        const char *route = !strcmp(t->upgrade.route,"github") ? "GitHub" :
                            !strcmp(t->upgrade.route,"custom") ? "自定义镜像" : "加速镜像";
        if (app_row(p,panel.details[!strcmp(state,"current") ? 1 : 2],"更新来源",route,0)) return -1;
    }
    return kl_core_font_size(p->font,kl_core_ui_text_size(p->w,26)) ||
           label(p,panel.hint,hint,1,0) ||
           kl_core_font_size(p->font,kl_core_ui_text_size(p->w,31)) ||
           app_row(p,panel.action,action,NULL,!busy) ||
           app_row(p,tool_row(g,6),"项目仓库与问题反馈  ›",NULL,0);
}
