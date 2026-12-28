/* The computer opens an authenticated SSH channel to this one-shot command.
 * No TCP listener, login files, diagnostics or browser profile on the Kindle. */
#define _GNU_SOURCE
#include "browser_assist.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/file.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static const char directory[] = "/var/run/kindle-legado-assist";
static const char ready[] = "ready.sock";
static const struct sockaddr_un pending = { .sun_family = AF_UNIX, .sun_path = "pending.sock" };
static volatile sig_atomic_t stopped;

static void stop(int sig) {
    (void)sig;
    stopped = 1;
}

static long long now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return -1;
    return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}

static int wait_io(struct pollfd *fds, nfds_t count, long long until) {
    while (!stopped) {
        long long now = now_ms();
        if (now < 0 || now >= until) break;
        int n = poll(fds, count, (int)(until - now));
        if (n < 0 && errno == EINTR) continue;
        return n > 0 && !stopped;
    }
    return 0;
}

static int nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0;
}

/* Keep the directory locked throughout the exchange, including after the
 * socket name disappears. A competing command must not replace a live UI. */
static int lock_directory(void) {
    struct stat st;
    umask(0077);
    if (mkdir(directory, 0700) && errno != EEXIST) return -1;
    int fd = open(directory, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (fd < 0) return -1;
    /* On classic firmware /var/run is setgid (group javauser). A newly
     * created private directory inherits that bit even with umask 077.
     * Only clear that bit on an already private, root-owned directory. */
    if (fstat(fd, &st) || st.st_uid != 0 || (st.st_mode & 05777) != 0700 ||
        flock(fd, LOCK_EX | LOCK_NB) ||
        ((st.st_mode & S_ISGID) && fchmod(fd, 0700)) || fchdir(fd)) {
        close(fd);
        return -1;
    }
    umask(0177);
    return fd;
}

/* Only remove a socket in our locked directory. A failed or killed SSH
 * process can leave a stale socket, never follow a link in its place. */
static int remove_socket(const char *path, const struct stat *owned) {
    struct stat st;
    if (lstat(path, &st)) return errno == ENOENT ? 0 : -1;
    if (!S_ISSOCK(st.st_mode) || st.st_uid || (st.st_mode & 07777) != 0600 ||
        (owned && (owned->st_dev != st.st_dev || owned->st_ino != st.st_ino))) return -1;
    return unlink(path);
}

static int accept_worker(int listener) {
    struct stat owned;
    if (remove_socket(ready, NULL) || remove_socket(pending.sun_path, NULL) ||
        nonblocking(listener) || bind(listener, (const struct sockaddr *)&pending, sizeof pending) ||
        lstat(pending.sun_path, &owned)) return -1;
    /* Publish only after listen succeeds. The worker never sees a socket
     * which is still waiting for the server to call listen(). */
    if (listen(listener, 1) || rename(pending.sun_path, ready)) {
        remove_socket(pending.sun_path, &owned);
        return -1;
    }
    struct pollfd fds[] = {{listener, POLLIN, 0}, {STDIN_FILENO, POLLIN, 0}};
    int worker = -1;
    /* The user must choose computer assistance on the device first. */
    if (wait_io(fds, 2, now_ms() + 180000) && !fds[1].revents && (fds[0].revents & POLLIN))
        worker = accept(listener, NULL, NULL);
    int failed = remove_socket(ready, &owned);
    if (worker < 0) return -1;
    struct ucred peer;
    socklen_t len = sizeof peer;
    // Local-only acknowledgement to bind the worker to the exact socket
    // the user confirmed. This never goes to the SSH output stream.
    uint64_t id = owned.st_ino;
    if (failed || getsockopt(worker, SOL_SOCKET, SO_PEERCRED, &peer, &len) ||
        len != sizeof peer || peer.uid != getuid() || nonblocking(worker) ||
        send(worker, &id, sizeof id, MSG_NOSIGNAL) != sizeof id) {
        close(worker);
        return -1;
    }
    return worker;
}

typedef struct {
    unsigned char data[16384];
    size_t offset, length;
} buffer;

/* Do not read EOF on a direction until its buffered bytes have reached
 * their destination. In particular the renderer can exit after its reply. */
static int pump(buffer *buf, int in, int out, short readable, short writable) {
    ssize_t n;
    if (!buf->length && (readable & (POLLIN | POLLHUP | POLLERR))) {
        n = read(in, buf->data, sizeof buf->data);
        if (n > 0) {
            buf->offset = 0;
            buf->length = (size_t)n;
            return 1;
        }
    } else if (buf->length && (writable & (POLLOUT | POLLHUP | POLLERR))) {
        n = write(out, buf->data + buf->offset, buf->length);
        if (n > 0) {
            buf->offset += (size_t)n;
            buf->length -= (size_t)n;
            return 1;
        }
    } else return 1;
    return n == 0 ? 0 : (errno == EINTR || errno == EAGAIN) ? 1 : -1;
}

static int relay(int worker) {
    buffer request = {0}, reply = {0};
    long long until = now_ms() + 310000;
    for (;;) {
        struct pollfd fds[] = {
            {reply.length ? -1 : STDIN_FILENO, POLLIN, 0},
            {request.length ? STDOUT_FILENO : -1, POLLOUT, 0},
            {worker, (request.length ? 0 : POLLIN) | (reply.length ? POLLOUT : 0), 0}
        };
        if (!wait_io(fds, 3, until)) return 1;
        if ((fds[0].revents | fds[1].revents | fds[2].revents) & POLLNVAL) return 1;
        if (fds[2].revents & (POLLERR | POLLHUP)) return 0;
        int result = pump(&reply, STDIN_FILENO, worker, fds[0].revents, fds[2].revents);
        if (result <= 0) return result < 0;
        result = pump(&request, worker, STDOUT_FILENO, fds[2].revents, fds[1].revents);
        if (result <= 0) return result < 0;
    }
}

int kl_browser_assist(void) {
    const char *ssh = getenv("SSH_CONNECTION");
    if (getuid() || geteuid() || !ssh || !*ssh || isatty(0) || isatty(1) || isatty(2)) return 1;
    struct rlimit limit = {0, 0};
    struct sigaction action = {.sa_handler = stop};
    sigemptyset(&action.sa_mask);
    if (setrlimit(RLIMIT_CORE, &limit) || signal(SIGPIPE, SIG_IGN) == SIG_ERR ||
        sigaction(SIGHUP, &action, NULL) || sigaction(SIGINT, &action, NULL) ||
        sigaction(SIGTERM, &action, NULL) || nonblocking(0) || nonblocking(1)) return 1;
    int lock = lock_directory();
    if (lock < 0) return 1;
    int listener = socket(AF_UNIX, SOCK_STREAM, 0);
    int worker = -1;
    if (listener >= 0) {
        worker = accept_worker(listener);
        close(listener);
    }
    int result = 1;
    if (worker >= 0) {
        result = relay(worker);
        close(worker);
    }
    close(lock);
    return result;
}
