// Linux adapter: read evdev without losing the tail of a batch.
#include "input_events.h"
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdlib.h>
#include <poll.h>
#include <time.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <linux/input.h>
#ifndef KL_CORE_KOBO_SAGE
#include <dirent.h>
#include <limits.h>
#include <sys/inotify.h>
#endif

#include "evdev.h"
#ifdef KL_CORE_KOBO_SAGE
#include "kobo/input_mapping.h"
#endif

// Older target headers may omit this optional evdev ioctl. Old kernels reject
// it with ENOTTY; their realtime timestamps must never be read as monotonic.
#ifndef EVIOCSCLOCKID
#define EVIOCSCLOCKID _IOW('E',0xa0,int)
#endif
#ifndef input_event_sec
#define input_event_sec time.tv_sec
#define input_event_usec time.tv_usec
#endif

static uint64_t event_time(const struct input_event *event,int monotonic) {
    int64_t seconds=(int64_t)event->input_event_sec,micros=(int64_t)event->input_event_usec;
    if(!monotonic || seconds<0 || micros<0 || micros>=1000000 ||
       (uint64_t)seconds>(UINT64_MAX-999u)/1000u)return 0;
    return (uint64_t)seconds*1000u+(uint64_t)micros/1000u;
}

#if defined(KL_DEVICE) && !defined(KL_CORE_KOBO_SAGE)
/* Older Type B kernels suppress unchanged coordinates but provide no slot
   snapshot. Only on exclusive open, invalidate idle slots so the next real
   touch supplies both axes. Never send a key or tracking ID. */
static void reset_idle_axes(kl_core_input *in, const struct input_absinfo *slot) {
    enum { count = sizeof(in->slots) / sizeof(in->slots[0]) };
    if (slot->minimum != 0 || slot->value < 0 || slot->value > slot->maximum ||
        slot->value >= count || in->touch_min_x < 0 || in->touch_min_y < 0) return;
    unsigned long caps[KL_CORE_BITS(KEY_MAX)] = {0}, keys[KL_CORE_BITS(KEY_MAX)] = {0};
    if (ioctl(in->fd_touch, EVIOCGBIT(EV_KEY, sizeof(caps)), caps) < 0 ||
        !kl_core_has_bit(caps, BTN_TOUCH)) return;

    /* Finish on the kernel's current slot. Keep the discovery
       descriptor read-only and close the optional writer immediately. */
    struct input_event frame[count * 3 + 1] = {0};
    int n = 0, slots = slot->maximum < count ? slot->maximum + 1 : count;
    for (int i = 1; i <= slots; ++i) {
        int index = (slot->value + i) % slots;
        frame[n++] = (struct input_event){.type=EV_ABS, .code=ABS_MT_SLOT, .value=index};
        frame[n++] = (struct input_event){.type=EV_ABS, .code=ABS_MT_POSITION_X, .value=-1};
        frame[n++] = (struct input_event){.type=EV_ABS, .code=ABS_MT_POSITION_Y, .value=-1};
    }
    frame[n++] = (struct input_event){.type=EV_SYN, .code=SYN_REPORT};
    char path[48];
    snprintf(path, sizeof(path), "/proc/self/fd/%d", in->fd_touch);
    int writer = open(path, O_WRONLY | O_NONBLOCK | O_CLOEXEC);
    if (writer < 0) return;
    struct pollfd queued = {in->fd_touch, POLLIN, 0};
    unsigned long idle[KL_CORE_BITS(KEY_MAX)] = {0};
    if (ioctl(in->fd_touch, EVIOCGKEY(sizeof(keys)), keys) >= 0 &&
        !memcmp(keys, idle, sizeof(keys)) && poll(&queued, 1, 0) == 0) {
        ssize_t bytes = write(writer, frame, (size_t)n * sizeof(frame[0]));
        if (bytes > 0 && (size_t)bytes != (size_t)n * sizeof(frame[0])) in->sync_lost = 1;
    }
    close(writer);
}
#endif

static void restore_touch_slot_axes(kl_core_input *in, int opening) {
    if(in->fd_touch<0||in->touch_protocol!=0)return;
    enum { count=sizeof(in->slots)/sizeof(in->slots[0]) };
    int32_t x[count+1]={ABS_MT_POSITION_X},y[count+1]={ABS_MT_POSITION_Y};
#ifdef KL_CORE_KOBO_SAGE
    x[0]=kl_core_kobo_touch_axis((uint16_t)x[0]);
    y[0]=kl_core_kobo_touch_axis((uint16_t)y[0]);
#endif
    /* Evdev only queues changed axes. A new tracking ID may arrive without
       coordinates or a slot number. Read positions without adopting contacts
       that were already down before the grab or the discard. */
    int snapshot = ioctl(in->fd_touch, EVIOCGMTSLOTS(sizeof(x)), x);
    int unsupported = snapshot < 0 && (errno == EINVAL || errno == ENOTTY);
    if(snapshot==0 && ioctl(in->fd_touch,EVIOCGMTSLOTS(sizeof(y)),y)==0){
        for(unsigned i=0;i<count;i++){
            in->slots[i].x=x[i+1];
            in->slots[i].y=y[i+1];
        }
    }
    struct input_absinfo slot;
    if(ioctl(in->fd_touch,EVIOCGABS(ABS_MT_SLOT),&slot)==0) {
        in->current_slot=slot.value;
#if defined(KL_DEVICE) && !defined(KL_CORE_KOBO_SAGE)
        if (opening && unsupported) reset_idle_axes(in, &slot);
#else
        (void)opening;
        (void)unsupported;
#endif
    }
}

static long long input_mono_ms(void) {
    struct timespec now = {0};
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    return (long long)now.tv_sec * 1000LL + now.tv_nsec / 1000000LL;
}

static int key_scan_due(const kl_core_input *in) {
    return in->key_retry_ms && input_mono_ms() >= in->key_retry_ms;
}

#ifndef KL_CORE_KOBO_SAGE
/* Keep the stock buttons and an external controller independent. A reconnect
   must not reopen the touch, power or orientation device or reset a gesture. */
static int detach_optional_keys(kl_core_input *in, int fd, const char *stage, int err) {
    if (fd < 0 || (fd != in->fd_keys && fd != in->fd_remote)) return 0;
    fprintf(stderr, "input: optional PagePress fd=%d detached (%s errno=%d)\n", fd, stage, err);
    close(fd);
    if (fd == in->fd_remote) {
        in->fd_remote = -1;
        in->clock_monotonic &= ~16u;
    } else {
        in->fd_keys = -1;
        in->clock_monotonic &= ~2u;
    }
    /* A replacement can already exist before HUP on the old descriptor. */
    in->key_retry_ms = input_mono_ms() + 500;
    return 1;
}

static int watch_input_dir(void) {
    int fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (fd >= 0 && inotify_add_watch(fd, "/dev/input", IN_CREATE | IN_MOVED_TO |
                                    IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF) < 0) {
        close(fd);
        fd = -1;
    }
    return fd;
}

static int event_index(const char *name) {
    if (strncmp(name, "event", 5) || name[5] < '0' || name[5] > '9') return -1;
    char *end;
    unsigned long index = strtoul(name + 5, &end, 10);
    return *end || index > INT_MAX ? -1 : (int)index;
}

static void scan_page_keys(kl_core_input *in, const int startup[4]) {
    /* Never shorten a sleep/idle timeout. Kernels without inotify only retry
       on the existing foreground event loop, not on a separate timer. */
    in->key_retry_ms = in->fd_key_watch < 0 ? input_mono_ms() + 3000 : 0;
    if (in->fd_keys >= 0 && in->fd_remote >= 0) return;
    DIR *dir = opendir("/dev/input");
    if (!dir) return;
    struct dirent *entry;
    while ((entry = readdir(dir)) != NULL) {
        int idx = event_index(entry->d_name);
        if (idx < 0) continue;
        /* Don't reopen already claimed devices or wake unrelated sensors. */
        if (startup && (idx == startup[0] || idx == startup[1] ||
                        idx == startup[2] || idx == startup[3])) continue;
        if (!kl_core_evdev_sysfs_has_ev(idx, 1UL << EV_KEY)) continue;
        int fd = openat(dirfd(dir), entry->d_name, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0) continue;
        if (!kl_core_evdev_match_kind(fd, 1, NULL, NULL, NULL)) {
            close(fd);
            continue;
        }
        int remote = kl_core_evdev_is_removable(fd);
        int *slot = remote ? &in->fd_remote : &in->fd_keys;
        if (*slot >= 0 || (!remote && ioctl(fd, EVIOCGRAB, 1) < 0)) {
            close(fd);
            continue;
        }
        int clock_id = CLOCK_MONOTONIC;
        if (!startup && !ioctl(fd, EVIOCSCLOCKID, &clock_id)) in->clock_monotonic |= remote ? 16u : 2u;
        *slot = fd;
        fprintf(stderr, "input: attached %s %s\n", remote ? "remote" : "PagePress", entry->d_name);
        if (in->fd_keys >= 0 && in->fd_remote >= 0) break;
    }
    closedir(dir);
}

/* One batch per pass so hotplug traffic cannot starve touch or power. */
static void page_keys_changed(kl_core_input *in, int failed) {
    _Alignas(struct inotify_event) char buf[1024];
    ssize_t n = failed ? -1 : read(in->fd_key_watch, buf, sizeof(buf));
    if (!failed && n < 0 && (errno == EAGAIN || errno == EINTR)) return;
    int changed = 0, lost = n <= 0;
    for (ssize_t at = 0; at < n; ) {
        const struct inotify_event *e = (const struct inotify_event *)(buf + at);
        if (e->mask & (IN_IGNORED | IN_MOVE_SELF | IN_DELETE_SELF | IN_UNMOUNT)) lost = 1;
        if (e->mask & IN_Q_OVERFLOW || (e->len && event_index(e->name) >= 0)) changed = 1;
        at += sizeof(*e) + e->len;
    }
    if (lost) {
        close(in->fd_key_watch);
        in->fd_key_watch = watch_input_dir();
    }
    if (changed || lost) {
        scan_page_keys(in, NULL);
        /* Some udev rules publish the node before it becomes readable. */
        if (in->fd_remote < 0) in->key_retry_ms = input_mono_ms() + 500;
    }
}
#endif

static int evdev_cache_prefix(char *prefix, size_t cap) {
    if (getenv("KL_CORE_RELEASE_TEST_FS")) return -1;
    const char *model = getenv("KL_CORE_DEVICE_MODEL");
    if (!model || !model[0]) return -1;
    FILE *bf = fopen("/proc/sys/kernel/random/boot_id", "rb");
    if (!bf) return -1;
    char boot[64] = {0};
    size_t got = fread(boot, 1, sizeof(boot) - 1, bf);
    fclose(bf);
    while (got && (boot[got - 1] == '\n' || boot[got - 1] == '\r' || boot[got - 1] == ' ')) boot[--got] = 0;
    if (!got) return -1;
    int n = snprintf(prefix, cap, "v1|%s|%s|", boot, model);
    return (n > 0 && (size_t)n < cap) ? 0 : -1;
}

static int evdev_cache_load(int want_orient, int *fd_touch, int *protocol, struct input_absinfo *x, struct input_absinfo *y,
                            int *fd_keys, int *fd_power, int *fd_orient, int idx[4]) {
    *fd_touch = *fd_keys = *fd_power = *fd_orient = -1;
    idx[0] = idx[1] = idx[2] = idx[3] = -1;
    char prefix[160];
    if (evdev_cache_prefix(prefix, sizeof(prefix))) return -1;
    FILE *fp = fopen("/var/run/kindle-legado-evdev-cache", "rb");
    if (!fp) return -1;
    struct stat st;
    if (fstat(fileno(fp), &st) || !S_ISREG(st.st_mode) || st.st_uid != getuid()) {
        fclose(fp);
        return -1;
    }
    char line[256] = {0};
    int ok = fgets(line, sizeof(line), fp) != NULL;
    fclose(fp);
    if (!ok) return -1;
    size_t plen = strlen(prefix);
    if (strncmp(line, prefix, plen) != 0) return -1;
    int parsed[4] = {-1, -1, -1, -1};
    if (sscanf(line + plen, "%d %d %d %d", &parsed[0], &parsed[1], &parsed[2], &parsed[3]) != 4) return -1;
    if (parsed[0] < 0 || parsed[0] >= 32) return -1;
    for (int k = 1; k < 4; k++) if (parsed[k] < -1 || parsed[k] >= 32) return -1;
    if (want_orient && parsed[3] < 0) return -1;
    int *slots[4] = {fd_touch, fd_keys, fd_power, fd_orient};
    for (int k = 0; k < 4; k++) {
        if (k == 3 && !want_orient) continue;
        if (parsed[k] < 0) continue;
        char path[64];
        snprintf(path, sizeof(path), "/dev/input/event%d", parsed[k]);
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0 || !kl_core_evdev_match_kind(fd, k, k == 0 ? protocol : NULL, k == 0 ? x : NULL, k == 0 ? y : NULL)) {
            if (fd >= 0) close(fd);
            for (int j = 0; j < 4; j++) {
                if (*slots[j] >= 0) { close(*slots[j]); *slots[j] = -1; }
                idx[j] = -1;
            }
            return -1;
        }
        *slots[k] = fd;
        idx[k] = parsed[k];
    }
    return 0;
}

static void evdev_cache_save(const int idx[4]) {
    char prefix[160], tmp[128];
    if (evdev_cache_prefix(prefix, sizeof(prefix))) return;
    int tn = snprintf(tmp, sizeof(tmp), "/var/run/kindle-legado-evdev-cache.tmp.%ld", (long)getpid());
    if (tn <= 0 || (size_t)tn >= sizeof(tmp)) return;
    FILE *fp = fopen(tmp, "wb");
    if (!fp) return;
    int ok = fprintf(fp, "%s%d %d %d %d\n", prefix, idx[0], idx[1], idx[2], idx[3]) > 0;
    if (fclose(fp) != 0) ok = 0;
    if (!ok || chmod(tmp, 0600) || rename(tmp, "/var/run/kindle-legado-evdev-cache")) unlink(tmp);
}

int kl_core_input_open(kl_core_input *in, uint32_t xres, uint32_t yres) {
    long long t0 = input_mono_ms();
    kl_core_input_init(in, xres, yres);
    if (!xres || !yres) return -1;
    struct input_absinfo x,y;
    in->orientation_kind=kl_core_input_orientation_kind(getenv("KL_CORE_DEVICE_MODEL"));
    int want_orient = in->orientation_kind && in->orientation_kind != 3;
    int idx[4] = {-1, -1, -1, -1};
    int cache_hit = !evdev_cache_load(want_orient, &in->fd_touch, &in->touch_protocol, &x, &y,
                                      &in->fd_keys, &in->fd_power, &in->fd_orientation, idx);
    if (!cache_hit) {
        kl_core_evdev_open_all(want_orient, &in->fd_touch, &in->touch_protocol, &x, &y,
                               &in->fd_keys, &in->fd_power, &in->fd_orientation, idx);
        if (in->fd_touch >= 0) evdev_cache_save(idx);
    }
    long long t_find = input_mono_ms();
    if(in->fd_touch<0){kl_core_input_close(in);return -1;}
#ifdef KL_CORE_KOBO_SAGE
    char touch_name[128]={0};
    if(in->orientation_kind!=3||in->touch_protocol!=0||in->fd_keys<0||in->fd_power<0||
       ioctl(in->fd_touch,EVIOCGNAME(sizeof(touch_name)-1),touch_name)<0||strcmp(touch_name,"Elan Touchscreen")||
       x.minimum!=0||x.maximum!=1919||y.minimum!=0||y.maximum!=1439||xres!=1440||yres!=1920){
        kl_core_input_close(in);return -1;
    }
    struct input_absinfo swap=x;x=y;y=swap;
#endif
    const char *reverse=getenv("KL_CORE_REVERSE_PAGE_KEYS");
    in->reverse_keys=reverse&&!strcmp(reverse,"1");
    in->touch_min_x = x.minimum; in->touch_max_x = x.maximum;
    in->touch_min_y = y.minimum; in->touch_max_y = y.maximum;
    // Own touch/PagePress while framework is stopped. close() releases the
    // grab even if the process is terminated by the independent watchdog.
#ifdef KL_CORE_KOBO_SAGE
    if (ioctl(in->fd_touch, EVIOCGRAB, 1) < 0 ||
        (in->fd_keys >= 0 && ioctl(in->fd_keys, EVIOCGRAB, 1) < 0)) {
        perror("input exclusive grab");
        kl_core_input_close(in);
        return -1;
    }
#else
    if (ioctl(in->fd_touch, EVIOCGRAB, 1) < 0) {
        perror("input exclusive grab");
        kl_core_input_close(in);
        return -1;
    }
    in->fd_key_watch = watch_input_dir();
    if (in->fd_keys >= 0 && kl_core_evdev_is_removable(in->fd_keys)) {
        in->fd_remote = in->fd_keys;
        in->fd_keys = -1;
    }
    /* Subscribe before scanning. Even a cache hit can lack a new controller. */
    int onboard = in->fd_keys;
    scan_page_keys(in, idx);
    if (onboard >= 0 && ioctl(onboard, EVIOCGRAB, 1) < 0)
        detach_optional_keys(in, onboard, "grab", errno); /* Keep the cached index for retry. */
#endif
    long long t_grab = input_mono_ms();
    if (in->touch_protocol == 0) {
        /* Older evdev drivers can drop unchanged axes and lack a slot snapshot. */
        for (unsigned i = 0; i < sizeof(in->slots) / sizeof(in->slots[0]); i++) {
            in->slots[i].x = KL_CORE_INPUT_AXIS_UNKNOWN;
            in->slots[i].y = KL_CORE_INPUT_AXIS_UNKNOWN;
        }
    }
    if (in->touch_protocol == 1) {
        in->slots[0].x = x.value;
        in->slots[0].y = y.value;
    }
    restore_touch_slot_axes(in, 1);
    int clock_id=CLOCK_MONOTONIC;
    int clock_fds[]={in->fd_touch,in->fd_keys,in->fd_power,in->fd_orientation,in->fd_remote};
    for(unsigned i=0;i<sizeof(clock_fds)/sizeof(*clock_fds);i++)if(clock_fds[i]>=0 && ioctl(clock_fds[i],EVIOCSCLOCKID,&clock_id)==0)
        in->clock_monotonic|=1u<<i;
    if(in->fd_orientation>=0){
        struct input_absinfo pressure;
        if(ioctl(in->fd_orientation,EVIOCGABS(ABS_PRESSURE),&pressure)==0){
            in->orientation_value=kl_core_input_orientation_value(in->orientation_kind,pressure.value);
            in->orientation_pending=in->orientation_value>=0;
        }
        fprintf(stderr,"input: orientation=%d kind=%d\n",in->fd_orientation,in->orientation_kind);
    }
    long long t_slots = input_mono_ms();
    fprintf(stderr, "input: touch=%d PagePress=%d power=%d range=%d..%d,%d..%d clock_monotonic=%u\n",
            in->fd_touch, in->fd_keys, in->fd_power, x.minimum, x.maximum, y.minimum, y.maximum, in->clock_monotonic);
    fprintf(stderr, "input_timing find_ms=%lld grab_ms=%lld slots_ms=%lld cache=%d idx=%d,%d,%d,%d\n",
            t_find - t0, t_grab - t_find, t_slots - t_grab, cache_hit, idx[0], idx[1], idx[2], idx[3]);
    return 0;
}

void kl_core_input_close(kl_core_input *in) {
    if (in->fd_touch >= 0) close(in->fd_touch);
    if (in->fd_keys >= 0) close(in->fd_keys);
    if (in->fd_remote >= 0) close(in->fd_remote);
    if (in->fd_key_watch >= 0) close(in->fd_key_watch);
    if (in->fd_power >= 0) close(in->fd_power);
    if (in->fd_orientation >= 0) close(in->fd_orientation);
    kl_core_input_init(in, 0, 0);
}

void kl_core_input_discard(kl_core_input *in) {
    if(!in)return;
    int fds[]={in->fd_touch,in->fd_keys,in->fd_power,in->fd_remote};
    struct input_event raw[16];
    int overflow=in->sync_lost;
    /* Only drop contacts. Evdev may omit any unchanged axis next time,
       including one held in an unread tail of the current batch. */
    if (in->pending_touch) {
        for (int k = in->pending_index; k < in->pending_count; k++) {
            kl_core_raw_event e = in->pending[k];
            if (e.type == EV_ABS) kl_core_input_axis(in, e.code, e.value);
            if (e.type == EV_SYN && e.code == SYN_DROPPED) overflow = 1;
        }
    }
#ifdef KL_CORE_KOBO_SAGE
    int kobo_direction=-1;
    kl_core_event kobo_cover=in->cover_pending;int have_kobo_cover=in->cover_pending_valid;
    if(in->orientation_kind==3&&in->lookahead_result==1&&in->lookahead.type==KL_CORE_EV_KEY&&
       (in->lookahead.code==35||in->lookahead.code==59)&&(in->lookahead.value==0||in->lookahead.value==1)){
        kobo_cover=in->lookahead;have_kobo_cover=1;
    }
    if(in->orientation_kind==3&&!in->pending_touch)
        for(int k=in->pending_index;k<in->pending_count;k++){
            int d=kl_core_kobo_portrait_direction(in->pending[k].type,in->pending[k].code,in->pending[k].value);
            if(d>=0)kobo_direction=d;
            kl_core_raw_event raw_cover=in->pending[k];
            if(raw_cover.type==KL_CORE_RAW_KEY&&(raw_cover.code==35||raw_cover.code==59)&&(raw_cover.value==0||raw_cover.value==1)){
                kobo_cover=(kl_core_event){.type=KL_CORE_EV_KEY,.code=raw_cover.code,.physical_code=raw_cover.code,.value=raw_cover.value,.at_ms=raw_cover.at_ms};have_kobo_cover=1;
            }
        }
#endif
    for(unsigned i=0;i<sizeof(fds)/sizeof(*fds);i++)if(fds[i]>=0){
        unsigned batch=0;
        for(;batch<64;batch++){
            ssize_t bytes=read(fds[i],raw,sizeof(raw));
            if(bytes<=0){
#ifndef KL_CORE_KOBO_SAGE
                if(bytes==0 || (errno!=EAGAIN && errno!=EWOULDBLOCK && errno!=EINTR))
                    detach_optional_keys(in, fds[i], "discard", bytes<0?errno:0);
#endif
                break;
            }
            if (fds[i] == in->fd_touch) {
                if (bytes % sizeof(raw[0])) { overflow = 1; break; }
                for (size_t k = 0; k < (size_t)bytes / sizeof(raw[0]); k++) {
                    if (raw[k].type == EV_SYN && raw[k].code == SYN_DROPPED) overflow = 1;
                    if (raw[k].type != EV_ABS) continue;
                    uint16_t code = raw[k].code;
#ifdef KL_CORE_KOBO_SAGE
                    code = kl_core_kobo_touch_axis(code);
#endif
                    kl_core_input_axis(in, code, raw[k].value);
                }
            }
#ifdef KL_CORE_KOBO_SAGE
            if(in->orientation_kind==3&&fds[i]==in->fd_keys){
                if(bytes%sizeof(raw[0])){overflow=1;break;}
                for(unsigned k=0;k<(unsigned)bytes/sizeof(raw[0]);k++){
                    int d=kl_core_kobo_portrait_direction(raw[k].type,raw[k].code,raw[k].value);
                    if(d>=0)kobo_direction=d;
                    if(raw[k].type==EV_KEY&&(raw[k].code==35||raw[k].code==59)&&(raw[k].value==0||raw[k].value==1)){
                        kobo_cover=(kl_core_event){.type=KL_CORE_EV_KEY,.code=raw[k].code,.physical_code=raw[k].code,.value=raw[k].value,.at_ms=event_time(&raw[k],(int)(in->clock_monotonic&2u))};have_kobo_cover=1;
                    }
                }
            }
#endif
        }
        if (batch == 64) {
#ifndef KL_CORE_KOBO_SAGE
            if (detach_optional_keys(in, fds[i], "discard overflow", 0)) continue;
#endif
            overflow = 1;
        }
    }
    /* Keep the sensor tail: a second hand switch may already follow the first
       one in this batch. Touch/key packets belong to the previous picture. */
    if(!in->pending_orientation)in->pending_count=in->pending_index=0;
#ifdef KL_CORE_KOBO_SAGE
    if(kobo_direction>=0){in->orientation_value=kobo_direction;in->orientation_pending=1;}
    in->cover_pending=kobo_cover;in->cover_pending_valid=have_kobo_cover;
#endif
    in->lookahead_result=0;memset(&in->lookahead,0,sizeof(in->lookahead));in->sync_lost=overflow;
    in->primary_slot=in->tracking_id=-1;in->is_down=0;in->pinch_active=0;
    memset(&in->type_a,0,sizeof(in->type_a));
    if(in->touch_protocol==3){in->type_a.touch=-1;in->type_a.blocked=in->type_a.await_fresh=1;}
    for(unsigned i=0;i<4;i++)in->slots[i].tracking_id=-1;
    restore_touch_slot_axes(in, 0);
#ifndef KL_CORE_KOBO_SAGE
    /* Process replacements queued while suspended, after dropping stale keys. */
    if (in->fd_key_watch >= 0) page_keys_changed(in, 0);
    if (key_scan_due(in)) scan_page_keys(in, NULL);
#endif
}
int kl_core_input_recover(kl_core_input *in) {
    if(!in||!in->sync_lost)return -1;
    uint32_t w=in->xres,h=in->yres;int flip_x=in->flip_x,flip_y=in->flip_y,rotation_reverse=in->rotation_reverse_keys;
    unsigned landscape=in->landscape;
    int landscape_page_keys=in->landscape_page_keys;
    kl_core_input_close(in);
    for(unsigned attempt=0;attempt<3;attempt++){
        if(!kl_core_input_open(in,w,h)){
            in->flip_x=flip_x;in->flip_y=flip_y;in->rotation_reverse_keys=rotation_reverse;in->landscape=landscape;
            in->landscape_page_keys=landscape_page_keys;
            kl_core_input_discard(in);if(in->sync_lost){kl_core_input_close(in);return -1;}return 0;
        }
        if(attempt<2){const struct timespec delay={0,100000000};nanosleep(&delay,NULL);}
    }
    return -1;
}
enum { INPUT_FDS = 6 };
static int input_pollfds(const kl_core_input *in, struct pollfd *fds) {
    int all[INPUT_FDS] = {in->fd_power,in->fd_orientation,in->fd_keys,in->fd_remote,in->fd_touch,in->fd_key_watch};
    int n = 0;
    for (unsigned i = 0; i < sizeof(all)/sizeof(*all); ++i)
        if (all[i] >= 0) fds[n++] = (struct pollfd){all[i], POLLIN, 0};
    return n;
}
int kl_core_input_wait(const kl_core_input *in,int wake_fd,int worker_fd,int timeout_ms) {
    struct pollfd fds[INPUT_FDS+2];nfds_t count=0;
    if(in){
        if(in->orientation_pending||in->lookahead_result||in->pending_index<in->pending_count||in->sync_lost)return 1;
#ifdef KL_CORE_KOBO_SAGE
        if(in->cover_pending_valid)return 1;
#endif
        count=input_pollfds(in,fds);
    }
    if(wake_fd>=0)fds[count++]=(struct pollfd){wake_fd,POLLIN,0};
    if(worker_fd>=0)fds[count++]=(struct pollfd){worker_fd,POLLIN,0};
    int rc=poll(fds,count,timeout_ms>0?timeout_ms:0);
    if(rc<0)return errno==EINTR?0:-1;
    return rc>0 || (in && key_scan_due(in));
}
int kl_core_input_ready(const kl_core_input *in) {
    return in&&kl_core_input_wait(in,-1,-1,0)>0;
}
int kl_core_input_poll(kl_core_input *in, kl_core_event *ev, int timeout_ms) {
    if(!in||!ev)return -1;
#ifdef KL_CORE_KOBO_SAGE
    if(in->sync_lost){memset(ev,0,sizeof(*ev));return -1;}
#endif
    if(in->lookahead_result){
        int result=in->lookahead_result;in->lookahead_result=0;
        if(result==1)*ev=in->lookahead;else memset(ev,0,sizeof(*ev));
        return result;
    }
#ifdef KL_CORE_KOBO_SAGE
    if(in->cover_pending_valid){*ev=in->cover_pending;in->cover_pending_valid=0;return 1;}
#endif
    if(in->orientation_pending){
        in->orientation_pending=0;memset(ev,0,sizeof(*ev));ev->type=KL_CORE_EV_ORIENTATION;ev->value=in->orientation_value;return 1;
    }
    int rc = kl_core_input_next_pending(in, ev);
    if (rc) return rc;
#ifndef KL_CORE_KOBO_SAGE
    if (key_scan_due(in)) scan_page_keys(in, NULL);
#endif
    struct pollfd pfd[INPUT_FDS];
    // Keys first; pending touch events are always consumed before polling again.
    int n = input_pollfds(in, pfd);
    if (!n) return -1;
    rc = poll(pfd, (nfds_t)n, timeout_ms > 0 ? timeout_ms : 0);
    if (rc < 0) return errno == EINTR ? 0 : -1;
    if (!rc) return 0;
    for (int i = 0; i < n; i++) {
        int failed = pfd[i].revents & (POLLERR | POLLHUP | POLLNVAL);
#ifndef KL_CORE_KOBO_SAGE
        if (pfd[i].fd == in->fd_key_watch) {
            if (pfd[i].revents) page_keys_changed(in, failed);
            continue;
        }
#endif
        if (failed) {
#ifndef KL_CORE_KOBO_SAGE
            if (detach_optional_keys(in, pfd[i].fd, "poll", 0)) continue;
#endif
            return -1;
        }
        if (!(pfd[i].revents & POLLIN)) continue;
        struct input_event raw[16];
        ssize_t bytes = read(pfd[i].fd, raw, sizeof(raw));
        if (bytes < 0) {
            if (errno == EAGAIN || errno == EINTR) continue;
#ifndef KL_CORE_KOBO_SAGE
            if (detach_optional_keys(in, pfd[i].fd, "read", errno)) continue;
#endif
            return -1;
        }
        if (!bytes || bytes % sizeof(raw[0])) {
#ifndef KL_CORE_KOBO_SAGE
            if (detach_optional_keys(in, pfd[i].fd, bytes ? "short read" : "eof", 0)) continue;
#endif
            return -1;
        }
        in->pending_count = in->pending_index = 0;
        in->pending_touch = pfd[i].fd == in->fd_touch;
        in->pending_orientation=pfd[i].fd==in->fd_orientation;
        int remote = pfd[i].fd == in->fd_remote;
        unsigned clock_bit=remote?16u:in->pending_orientation?8u:in->pending_touch?1u:pfd[i].fd==in->fd_keys?2u:4u;
        for (size_t k = 0; k < (size_t)bytes / sizeof(raw[0]); k++){
            /* Only accept page turns from external, possibly composite HID devices. */
            if (remote && (raw[k].type != EV_KEY ||
                           (raw[k].code != KEY_PAGEUP && raw[k].code != KEY_PAGEDOWN))) continue;
            in->pending[in->pending_count++] = (kl_core_raw_event){raw[k].type, raw[k].code, raw[k].value,
                event_time(&raw[k],(int)(in->clock_monotonic&clock_bit))};
#ifdef KL_CORE_KOBO_SAGE
            if(in->pending_touch&&raw[k].type==EV_ABS){
                in->pending[k].code=kl_core_kobo_touch_axis(raw[k].code);
            }
#endif
        }
        if (getenv("KL_CORE_INPUT_DEBUG")) {
            for (int k = 0; k < in->pending_count; k++)
                fprintf(stderr, "raw %s fd=%d type=%u code=%u value=%d\n",
                        in->pending_touch ? "touch" : "key", pfd[i].fd, in->pending[k].type, in->pending[k].code, in->pending[k].value);
        }
        rc = kl_core_input_next_pending(in, ev);
        if (rc) return rc;
    }
    return 0;
}

int kl_core_input_poll_drag(kl_core_input *in,kl_core_event *ev,int timeout_ms) {
    int rc=kl_core_input_poll(in,ev,timeout_ms);
    if(rc!=1||ev->type!=KL_CORE_EV_TOUCH_MOVE)return rc;
    for(unsigned count=1;count<256;count++){
        kl_core_event next;rc=kl_core_input_poll(in,&next,0);
        if(!rc)break;
        if(rc==1&&next.type==KL_CORE_EV_TOUCH_MOVE){*ev=next;continue;}
        in->lookahead_result=rc;
        if(rc==1)in->lookahead=next;
        break;
    }
    return 1;
}
