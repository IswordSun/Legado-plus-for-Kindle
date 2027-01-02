/* Linux replay. FIFOs in a private directory provide real HUP and inotify
   events. Mock only hardware metadata, cache paths and the monotonic clock.
   cc -std=gnu11 -Inative/core tests/c/page_keys_hotplug.c native/core/input/input_events.c -o keys */
#undef NDEBUG
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { TOUCH, INTERNAL, POWER, SENSOR, BLUETOOTH, USB, OTHER };
static struct node { int writer, role; ino_t ino; } nodes[8];
static int busy, no_watch, scans, grabs;
static long now = 10000;

static void plug(int i, int role) {
    char path[32];
    snprintf(path, sizeof(path), "input/event%d", i);
    assert(mkfifo(path, 0600) == 0);
    int fd = open(path, O_RDWR | O_NONBLOCK);
    struct stat st;
    assert(fd >= 0 && !fstat(fd, &st));
    nodes[i] = (struct node){fd, role, st.st_ino};
}

static void unplug(int i) {
    char path[32];
    snprintf(path, sizeof(path), "input/event%d", i);
    assert(!unlink(path));
    close(nodes[i].writer);
    nodes[i].ino = 0;
}

static int role(int fd) {
    struct stat st;
    assert(fd >= 0 && !fstat(fd, &st));
    for (unsigned i = 0; i < sizeof(nodes)/sizeof(*nodes); ++i)
        if (nodes[i].ino == st.st_ino) return nodes[i].role;
    return -1;
}

static void emit(int i, int type, int code, int value) {
    struct input_event event = {.type=type, .code=code, .value=value};
    event.input_event_sec = 12;
    assert(write(nodes[i].writer, &event, sizeof(event)) == sizeof(event));
}

static void bit(void *arg, unsigned n) {
    ((unsigned char *)arg)[n / 8] |= 1u << (n % 8);
}

static int device_ioctl(int fd, unsigned long req, void *arg);
static int device_open(const char *s, int flags) {
    if (!strncmp(s, "/dev/input/", 11)) return open(s+5, flags);
    errno = ENOENT; /* No sysfs fast path for the synthetic devices. */
    return -1;
}

static const char *local_path(const char *s) {
    return !strncmp(s, "/var/run/", 9) ? s+9 : s;
}

static int guest_clock(clockid_t clock, struct timespec *ts) {
    assert(clock == CLOCK_MONOTONIC);
    *ts = (struct timespec){now/1000, (now%1000)*1000000};
    return 0;
}

#define open(p,f) device_open(p,f)
#define opendir(p) (++scans, opendir("input"))
#define inotify_add_watch(fd,p,mask) (no_watch ? -1 : inotify_add_watch(fd,"input",mask))
#define ioctl(fd,r,a) device_ioctl(fd,r,(void *)(uintptr_t)(a))
#define clock_gettime guest_clock
#define fopen(p,m) fopen(local_path(p),m)
#define chmod(p,m) chmod(local_path(p),m)
#define rename(a,b) rename(local_path(a),local_path(b))
#define unlink(p) unlink(local_path(p))
#include "input/input.c"
#undef open
#undef opendir
#undef inotify_add_watch
#undef ioctl
#undef clock_gettime
#undef fopen
#undef chmod
#undef rename
#undef unlink

static int device_ioctl(int fd, unsigned long req, void *arg) {
    int r = role(fd);
    if (req == EVIOCGID) {
        ((struct input_id *)arg)->bustype = r==BLUETOOTH ? BUS_BLUETOOTH : r==USB ? BUS_USB : BUS_HOST;
    } else if (req == EVIOCGRAB) {
        assert(r == INTERNAL || r == TOUCH);
        if (r == INTERNAL) {
            ++grabs;
            if (busy) { errno = EBUSY; return -1; }
        }
    } else if (req == EVIOCSCLOCKID) {
        if (r == USB) { errno = ENOTTY; return -1; }
    } else if (req == EVIOCGBIT(EV_ABS,KL_CORE_BITS(ABS_MAX)*sizeof(unsigned long))) {
        if (r == TOUCH) { bit(arg, ABS_X); bit(arg, ABS_Y); }
        if (r == SENSOR) bit(arg, ABS_PRESSURE);
    } else if (req == EVIOCGBIT(EV_KEY,KL_CORE_BITS(KEY_MAX)*sizeof(unsigned long))) {
        if (r == TOUCH) bit(arg, BTN_TOUCH);
        if (r == INTERNAL || r == BLUETOOTH || r == USB) {
            bit(arg, KEY_PAGEUP);
            bit(arg, KEY_PAGEDOWN);
        }
        if (r == POWER || r == BLUETOOTH || r == USB) bit(arg, KEY_POWER);
    } else if (r == TOUCH && (req == EVIOCGABS(ABS_X) || req == EVIOCGABS(ABS_Y))) {
        *(struct input_absinfo *)arg = (struct input_absinfo){.maximum=1023};
    } else if (r == SENSOR && req == EVIOCGABS(ABS_PRESSURE)) {
        *(struct input_absinfo *)arg = (struct input_absinfo){.minimum=15,.maximum=22,.value=15};
    } else {
        errno = EINVAL;
        return -1;
    }
    return 0;
}

static void start(kl_core_input *in) {
    assert(!kl_core_input_open(in, 758, 1024));
    assert(role(in->fd_power) == POWER && role(in->fd_touch) == TOUCH);
    if (in->orientation_kind) assert(role(in->fd_orientation) == SENSOR);
    in->orientation_pending = 0;
}

static void attach(kl_core_input *in, int expected) {
    kl_core_event e;
    if (in->fd_key_watch < 0) now += 3100;
    assert(kl_core_input_wait(in, -1, -1, 100) == 1);
    assert(kl_core_input_poll(in, &e, 0) == 0);
    assert(role(in->fd_remote) == expected && !in->sync_lost);
}

static void key(kl_core_input *in, int i, int code, unsigned expected) {
    kl_core_event e;
    emit(i, EV_KEY, code, 1);
    assert(kl_core_input_poll(in, &e, 0)==1 && e.type==KL_CORE_EV_KEY);
    assert(e.code==expected && e.value==1);
    assert(e.at_ms == (nodes[i].role==USB ? 0 : 12000));
}

static int descriptor_count(void) {
    DIR *dir = opendir("/proc/self/fd");
    assert(dir);
    int count = 0;
    while (readdir(dir)) ++count;
    closedir(dir);
    return count;
}

int main(int argc, char **argv) {
    assert(argc==2);
    char dir[]="/tmp/kl-keys-XXXXXX";
    assert(mkdtemp(dir) && !chdir(dir) && !mkdir("input",0700));
    setenv("KL_CORE_DEVICE_MODEL", argv[1], 1);
    unsetenv("KL_CORE_RELEASE_TEST_FS");
    unsetenv("KL_CORE_REVERSE_PAGE_KEYS");
    kl_core_input in;
    kl_core_event e;
    int initial = descriptor_count();
    plug(0,TOUCH); plug(1,INTERNAL); plug(2,POWER); plug(3,SENSOR);
    busy = 1;
    start(&in);
    assert(in.fd_keys < 0 && grabs == 1);
    char line[256];
    FILE *cache = fopen("kindle-legado-evdev-cache", "r");
    assert(cache && fgets(line, sizeof(line), cache) && strstr(line, "|0 1 2 "));
    fclose(cache);
    kl_core_input_close(&in);
    busy = 0;
    start(&in);
    assert(grabs == 2 && in.fd_keys >= 0);
    key(&in,1,KEY_PAGEUP,KEY_PAGEUP);
    int original = in.fd_keys;
    int before = scans;
    if (in.fd_key_watch >= 0) {
        for (int i=0; i<60; ++i) { now+=1000; assert(!kl_core_input_ready(&in)); }
        assert(scans==before);
    }
    printf("PASS busy grab retry, watch=%d idle scans=%d\n",in.fd_key_watch>=0,scans-before);

    plug(4,BLUETOOTH);
    attach(&in,BLUETOOTH);
    assert(kl_core_input_has_page_buttons(&in,argv[1]));
    emit(4,EV_KEY,KEY_POWER,1);
    emit(4,EV_KEY,KEY_BACK,1);
    key(&in,4,KEY_PAGEDOWN,KEY_PAGEDOWN);
    key(&in,1,KEY_PAGEUP,KEY_PAGEUP);
    unplug(4);
    emit(0,EV_ABS,ABS_X,150); emit(0,EV_ABS,ABS_Y,140);
    emit(0,EV_KEY,BTN_TOUCH,1); emit(0,EV_SYN,SYN_REPORT,0);
    assert(kl_core_input_poll(&in,&e,0)==1 && e.type==KL_CORE_EV_TOUCH_DOWN);
    assert(in.fd_remote<0 && !(in.clock_monotonic & 16u) && in.fd_keys==original);
    plug(5,USB);
    attach(&in,USB);
    emit(0,EV_KEY,BTN_TOUCH,0); emit(0,EV_SYN,SYN_REPORT,0);
    assert(kl_core_input_poll(&in,&e,0)==1 && e.type==KL_CORE_EV_TOUCH_UP);
    in.reverse_keys=1;
    key(&in,5,KEY_PAGEDOWN,KEY_PAGEUP);
    in.reverse_keys=0;
    key(&in,2,KEY_POWER,KEY_POWER);
    puts("PASS mixed input, touch held during reconnect, key filtering and clock reset");

    /* Sleep: ignore all input, then replace the controller under the same name. */
    unplug(5); plug(5,BLUETOOTH);
    assert(!kl_core_input_wait(NULL,-1,-1,0));
    now += 4000;
    kl_core_input_discard(&in);
    if (in.fd_remote<0) { now+=4000; attach(&in,BLUETOOTH); }
    key(&in,5,KEY_PAGEUP,KEY_PAGEUP);
    int connected = descriptor_count();
    for (int n=0; n<12; ++n) {
        unplug(5);
        assert(!kl_core_input_poll(&in,&e,0) && in.fd_remote<0);
        plug(5,USB);
        attach(&in,USB);
        key(&in,5,KEY_PAGEDOWN,KEY_PAGEDOWN);
        assert(descriptor_count()==connected);
    }
    /* Some reconnects publish a replacement before the old fd reports HUP.
       Drain the notification first so no new CREATE is left to help us. */
    plug(4,BLUETOOTH);
    assert(!kl_core_input_poll(&in,&e,0) && role(in.fd_remote)==USB);
    unplug(5);
    assert(!kl_core_input_poll(&in,&e,0) && in.fd_remote<0);
    now+=600;
    attach(&in,BLUETOOTH);
    key(&in,4,KEY_PAGEUP,KEY_PAGEUP);
    assert(descriptor_count()==connected);
    puts("PASS replacement before HUP, no descriptor growth");
    assert(grabs==2 && in.fd_keys==original);
    kl_core_input_close(&in);
    unplug(1); unplug(4); plug(1,BLUETOOTH);
    int stale[4]={0,1,1,3};
    evdev_cache_save(stale);
    int preflight=kl_core_evdev_find(2,NULL,NULL,NULL);
    assert(role(preflight)==POWER);
    close(preflight);
    start(&in);
    assert(in.fd_keys<0 && role(in.fd_remote)==BLUETOOTH);
    unplug(1);kl_core_input_discard(&in);
    assert(in.fd_remote<0 && !kl_core_input_poll(&in,&e,0));
    key(&in,2,KEY_POWER,KEY_POWER);
    kl_core_input_close(&in);
    puts("PASS wake, twelve hotplug cycles and old composite power index");

    /* Old builds may already have cached a missing optional device. */
    int absent[4]={0,-1,2,3};
    evdev_cache_save(absent);
    plug(7,USB);
    start(&in);
    assert(in.fd_keys<0 && role(in.fd_remote)==USB);
    key(&in,7,KEY_PAGEDOWN,KEY_PAGEDOWN);
    kl_core_input_close(&in);
    unplug(7);
    puts("PASS controller present at startup with stale negative cache");

    no_watch=1;
    start(&in);
    assert(in.fd_remote<0 && in.fd_key_watch<0);
    plug(6,USB);
    assert(!kl_core_input_ready(&in));
    attach(&in,USB);
    key(&in,6,KEY_PAGEUP,KEY_PAGEUP);
    unplug(6);kl_core_input_discard(&in);
    unplug(2);
    assert(kl_core_input_poll(&in,&e,0)==-1 && !in.sync_lost);
    kl_core_input_close(&in);
    unplug(0);unplug(3);
    unlink("kindle-legado-evdev-cache");
    assert(!rmdir("input") && !chdir("/tmp") && !rmdir(dir));
    assert(descriptor_count()==initial);
    puts("PASS no-watch fallback, required power failure");
    return 0;
}
