/* Linux replay using a nonblocking pipe in place of the touchscreen.
   cc -std=gnu11 -Inative/core tests/c/legacy_touch_evdev.c native/core/input/input_events.c -o touch-test */
#undef NDEBUG
#include <assert.h>
#include <stdint.h>
#include <sys/ioctl.h>

static int fake_ioctl(unsigned long request, void *arg);
#define ioctl(fd, request, arg) ((void)(fd), fake_ioctl((request), (void *)(uintptr_t)(arg)))
#define KL_DEVICE 1
#include "input/input.c"
#undef ioctl

static int held, snapshot;
static int fake_ioctl(unsigned long request, void *arg) {
    const size_t bytes = KL_CORE_BITS(KEY_MAX) * sizeof(unsigned long);
    if (request == EVIOCGABS(ABS_MT_SLOT)) {
        *(struct input_absinfo *)arg = (struct input_absinfo){.value = 1, .maximum = 10};
    } else if (request == EVIOCGMTSLOTS(5 * sizeof(int32_t))) {
        if (!snapshot) { errno = EINVAL; return -1; }
        int32_t *axis = arg;
        axis[2] = axis[0] == ABS_MT_POSITION_X ? 84 : 169;
    } else if (request == EVIOCGBIT(EV_KEY, bytes) || request == EVIOCGKEY(bytes)) {
        if (held || request == EVIOCGBIT(EV_KEY, bytes))
            ((unsigned char *)arg)[BTN_TOUCH / 8] |= 1u << (BTN_TOUCH % 8);
    } else {
        assert(0 && "unexpected input ioctl");
    }
    return 0;
}

int main(void) {
    int pipefd[2];
    assert(pipe(pipefd) == 0);
    assert(fcntl(pipefd[0], F_SETFL, O_NONBLOCK) == 0);
    kl_core_input in;
    kl_core_input_init(&in, 758, 1024);
    in.fd_touch = pipefd[0];
    in.touch_max_x = 757;
    in.touch_max_y = 1023;
    kl_core_event event;

    snapshot = 1;
    restore_touch_slot_axes(&in, 1);
    assert(!kl_core_input_ready(&in) && in.current_slot == 1);
    assert(in.slots[1].x == 84 && in.slots[1].y == 169 && in.slots[1].tracking_id == -1);
    snapshot = 0;
    held = 1;
    restore_touch_slot_axes(&in, 1);
    assert(!kl_core_input_ready(&in));
    held = 0;
    restore_touch_slot_axes(&in, 1);
    assert(kl_core_input_ready(&in));
    assert(kl_core_input_poll(&in, &event, 0) == 0 && !kl_core_input_ready(&in));
    assert(!in.is_down && in.current_slot == 1);
    for (int i = 0; i < 4; ++i) {
        assert(in.slots[i].x == KL_CORE_INPUT_AXIS_UNKNOWN);
        assert(in.slots[i].y == KL_CORE_INPUT_AXIS_UNKNOWN);
        assert(in.slots[i].tracking_id == -1);
    }

    /* Half of an old frame has already been read. Discard the gesture
       across the batch boundary but keep both changed coordinates. */
    in.pending_touch = 1;
    in.pending_count = 2;
    in.pending[0] = (kl_core_raw_event){.type=EV_ABS, .code=ABS_MT_TRACKING_ID, .value=8};
    in.pending[1] = (kl_core_raw_event){.type=EV_ABS, .code=ABS_MT_POSITION_X, .value=230};
    const struct input_event tail[] = {
        {.type=EV_ABS, .code=ABS_MT_POSITION_Y, .value=340},
        {.type=EV_SYN, .code=SYN_REPORT}
    };
    assert(write(pipefd[1], tail, sizeof(tail)) == sizeof(tail));
    restore_touch_slot_axes(&in, 1); /* A queued event must prevent priming. */
    kl_core_input_discard(&in);
    assert(!kl_core_input_ready(&in) && !in.is_down && in.slots[1].tracking_id == -1);
    const struct input_event next[] = {
        {.type=EV_ABS, .code=ABS_MT_TRACKING_ID, .value=-1},
        {.type=EV_SYN, .code=SYN_REPORT},
        {.type=EV_ABS, .code=ABS_MT_TRACKING_ID, .value=9},
        {.type=EV_SYN, .code=SYN_REPORT},
    };
    assert(write(pipefd[1], next, sizeof(next)) == sizeof(next));
    assert(kl_core_input_poll(&in, &event, 0) == 1);
    assert(event.type == KL_CORE_EV_TOUCH_DOWN && event.x == 230 && event.y == 340);
    assert(!kl_core_input_ready(&in));

    /* Optional PagePress hangup detaches cleanly without aborting touch input. */
    int keys_pipe[2];
    assert(pipe(keys_pipe) == 0);
    assert(fcntl(keys_pipe[0], F_SETFL, O_NONBLOCK) == 0);
    in.fd_keys = keys_pipe[0];
    in.clock_monotonic = 3u;
    close(keys_pipe[1]);
    assert(kl_core_input_poll(&in, &event, 0) == 0);
    assert(in.fd_keys == -1 && (in.clock_monotonic & 2u) == 0 && !in.sync_lost);
    const struct input_event release[] = {
        {.type=EV_ABS, .code=ABS_MT_TRACKING_ID, .value=-1},
        {.type=EV_SYN, .code=SYN_REPORT},
    };
    assert(write(pipefd[1], release, sizeof(release)) == sizeof(release));
    assert(kl_core_input_poll(&in, &event, 0) == 1);
    assert(event.type == KL_CORE_EV_TOUCH_UP && event.x == 230 && event.y == 340);
    assert(!kl_core_input_ready(&in));

    /* Discard also detaches an already-disconnected optional PagePress node. */
    int keys_pipe2[2];
    assert(pipe(keys_pipe2) == 0);
    assert(fcntl(keys_pipe2[0], F_SETFL, O_NONBLOCK) == 0);
    in.fd_keys = keys_pipe2[0];
    in.clock_monotonic = 3u;
    close(keys_pipe2[1]);
    kl_core_input_discard(&in);
    assert(in.fd_keys == -1 && (in.clock_monotonic & 2u) == 0 && !in.sync_lost);
    assert(!kl_core_input_ready(&in));

    const struct input_event lost = {.type=EV_SYN, .code=SYN_DROPPED};
    assert(write(pipefd[1], &lost, sizeof(lost)) == sizeof(lost));
    kl_core_input_discard(&in);
    kl_core_input_discard(&in);
    assert(kl_core_input_poll(&in, &event, 0) == -1 && in.sync_lost);
    kl_core_input_close(&in);
    close(pipefd[1]);

    /* Touch device hangup remains fatal. */
    int touch_hup[2];
    assert(pipe(touch_hup) == 0);
    assert(fcntl(touch_hup[0], F_SETFL, O_NONBLOCK) == 0);
    kl_core_input_init(&in, 758, 1024);
    in.fd_touch = touch_hup[0];
    close(touch_hup[1]);
    assert(kl_core_input_poll(&in, &event, 0) == -1 && !in.sync_lost);
    kl_core_input_close(&in);
    puts("result evdev replay OK");
    return 0;
}
