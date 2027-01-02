/* Kernel input replay for a disposable Kindle firmware emulator. Uinput
   supplies the external device when present. No radio or physical device. */
#undef NDEBUG
#include <assert.h>
#include <linux/uinput.h>
#include "input/input.c"

static int controller(int bus, int pages) {
    int fd = open("/dev/input/uinput", O_WRONLY | O_CLOEXEC);
    if (fd < 0) fd = open("/dev/uinput", O_WRONLY | O_CLOEXEC);
    assert(fd >= 0);
    assert(ioctl(fd, UI_SET_EVBIT, EV_KEY) == 0);
    if (pages) {
        assert(ioctl(fd, UI_SET_KEYBIT, KEY_PAGEUP) == 0);
        assert(ioctl(fd, UI_SET_KEYBIT, KEY_PAGEDOWN) == 0);
        assert(ioctl(fd, UI_SET_KEYBIT, KEY_POWER) == 0);
    } else {
        /* Occupy the old event number without matching a page controller. */
        assert(ioctl(fd, UI_SET_KEYBIT, KEY_F13) == 0);
    }
    struct uinput_user_dev u = {0};
    snprintf(u.name, sizeof(u.name), "Legado test %s %d", pages ? "pages" : "other", bus);
    u.id.bustype = bus;
    assert(write(fd, &u, sizeof(u)) == sizeof(u));
    assert(ioctl(fd, UI_DEV_CREATE) == 0);
    return fd;
}

static void unplug(int fd) {
    assert(ioctl(fd, UI_DEV_DESTROY) == 0);
    close(fd);
}

static void wait_remote(kl_core_input *in, int connected) {
    long long start = input_mono_ms();
    while ((in->fd_remote >= 0) != connected) {
        assert(input_mono_ms() - start < 6500);
        kl_core_event e;
        int ready = kl_core_input_wait(in, -1, -1, 100);
        assert(ready >= 0);
        if (ready) {
            int rc = kl_core_input_poll(in, &e, 0);
            assert(rc >= 0 && !(rc && e.type == KL_CORE_EV_KEY && e.value == 1));
        }
    }
    printf("remote=%d wait_ms=%lld\n", connected, input_mono_ms() - start);
}

static void press(kl_core_input *in, int writer, int key) {
    const struct input_event events[] = {
        {.type=EV_KEY,.code=key,.value=1}, {.type=EV_SYN,.code=SYN_REPORT},
        {.type=EV_KEY,.code=key,.value=0}, {.type=EV_SYN,.code=SYN_REPORT}
    };
    for (int i=0; i<4; ++i)
        assert(write(writer, &events[i], sizeof(events[i])) == sizeof(events[i]));
    int received = 0;
    long long start = input_mono_ms();
    while (received < 2) {
        assert(input_mono_ms() - start < 2000);
        kl_core_event e;
        int rc = kl_core_input_poll(in, &e, 50);
        assert(rc >= 0);
        if (!rc || e.type != KL_CORE_EV_KEY) continue;
        assert(e.code == (unsigned)key && e.value == 1 - received);
        received++;
    }
}

static void onboard(kl_core_input *in, int key) {
    char path[64], name[128] = {0};
    assert(in->fd_keys >= 0 && !kl_core_evdev_is_removable(in->fd_keys));
    snprintf(path, sizeof(path), "/proc/self/fd/%d", in->fd_keys);
    int writer = open(path, O_WRONLY | O_NONBLOCK | O_CLOEXEC);
    assert(writer >= 0 && ioctl(writer, EVIOCGNAME(sizeof(name)-1), name) >= 0);
    press(in, writer, key);
    close(writer);
    printf("PASS onboard %s key %d\n", name, key);
}

int main(int argc, char **argv) {
    const char *emulator = getenv("KL_TEST_EMULATOR");
    if (argc != 2 || !emulator || strcmp(emulator, "1")) return 2;
    setvbuf(stdout, NULL, _IOLBF, 0);
    setenv("KL_CORE_DEVICE_MODEL", argv[1], 1);
    setenv("KL_CORE_RELEASE_TEST_FS", "1", 1);
    unsetenv("KL_CORE_REVERSE_PAGE_KEYS");
    kl_core_input in;
    assert(!kl_core_input_open(&in, 1072, 1448));
    int touch = in.fd_touch, keys = in.fd_keys, power = in.fd_power, orientation = in.fd_orientation;
    assert(in.fd_remote < 0 && touch >= 0 && power >= 0);
    printf("watch=%d primary=%d\n", in.fd_key_watch, keys);
    kl_core_input_discard(&in);
    int has_keys = !strcmp(argv[1], "Voyage") || !strncmp(argv[1], "Oasis", 5);
    if (has_keys) onboard(&in, KEY_PAGEDOWN);
    if (access("/dev/input/uinput", F_OK) && access("/dev/uinput", F_OK)) {
        /* Oasis firmware has gpio-keys but no uinput. Simulate the HUP on a
           separate pipe and exercise the kernel-backed keys on both sides. */
        assert(has_keys);
        int pipefd[2];
        assert(pipe(pipefd) == 0);
        in.fd_remote = pipefd[0];
        close(pipefd[1]);
        kl_core_event event;
        assert(!kl_core_input_poll(&in, &event, 50) && in.fd_remote == -1);
        assert(in.fd_touch == touch && in.fd_power == power && in.fd_keys == keys);
        assert(in.fd_orientation == orientation && !in.sync_lost);
        onboard(&in, KEY_PAGEUP);
        kl_core_input_close(&in);
        puts("PASS kernel onboard keys across simulated detach (no uinput)");
        return 0;
    }
    int bt = controller(BUS_BLUETOOTH, 1);
    wait_remote(&in, 1);
    struct stat first, second;
    assert(!fstat(in.fd_remote, &first));
    press(&in, bt, KEY_PAGEDOWN);
    if (has_keys) onboard(&in, KEY_PAGEUP);
    unplug(bt);
    wait_remote(&in, 0);
    int other = controller(BUS_USB, 0);
    int usb = controller(BUS_USB, 1);
    wait_remote(&in, 1);
    assert(!fstat(in.fd_remote, &second));
    assert(first.st_rdev != second.st_rdev);
    press(&in, usb, KEY_PAGEUP);
    /* While suspended only power notifications are polled. Reconnect before
       the reader drains the old key fd, then exercise the wake discard. */
    unplug(usb);
    unplug(other);
    bt = controller(BUS_BLUETOOTH, 1);
    assert(!kl_core_input_wait(NULL, -1, -1, 150));
    kl_core_input_discard(&in);
    wait_remote(&in, 1);
    press(&in, bt, KEY_PAGEDOWN);
    unplug(bt);
    wait_remote(&in, 0);
    assert(in.fd_touch == touch && in.fd_power == power && in.fd_keys == keys);
    assert(in.fd_orientation == orientation && !in.sync_lost);
    if (has_keys) onboard(&in, KEY_PAGEUP);
    kl_core_input_close(&in);
    puts("PASS kernel uinput reconnect, renumber, wake discard, page events");
    return 0;
}
