// Start a fresh, unprivileged WebKit process in the optional browser root.
// No browser profile, environment variables or user storage are inherited.
#include <fcntl.h>
#include <sched.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <grp.h>
#include <signal.h>
#include <stdio.h>
#include <errno.h>
#include <string.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <unistd.h>

static int failed(int line) {
    fprintf(stderr,"browser launcher step %d: %s\n",line,strerror(errno)); return 1;
}

enum { MIN_AVAILABLE = 320, NORMAL_AVAILABLE = 384 };
static const char group[] = "/sys/fs/cgroup/memory/kl-browser";

static unsigned available_mib(void) {
    FILE *mem = fopen("/proc/meminfo", "r");
    if (!mem) return 0;
    unsigned long available = 0;
    char line[128];
    while (fgets(line,sizeof(line),mem))
        if (sscanf(line,"MemAvailable: %lu kB",&available)==1) break;
    fclose(mem);
    unsigned mib = available / 1024;
#ifdef KL_BROWSER_TEST_CAP_MIB
    // Replay memory pressure without consuming the simulator's system RAM.
    if (mib > KL_BROWSER_TEST_CAP_MIB) mib = KL_BROWSER_TEST_CAP_MIB;
#endif
    return mib;
}

static unsigned browser_limit(unsigned available) {
    if (available < MIN_AVAILABLE) return 0;
    if (available < NORMAL_AVAILABLE) return available < 336 ? available - 112 : 224;
    return available < 640 ? available - 160 : 480;
}

// The WPE runtime brings its own libraries, but cannot supply missing kernel
// isolation. Never start a renderer without these capabilities.
static const char *unsupported(void) {
    struct utsname sys;
    unsigned major, minor;
    if (uname(&sys) || sscanf(sys.release, "%u.%u", &major, &minor) != 2 ||
        major < 3 || (major == 3 && minor < 2)) return "kernel";
    if (access("/proc/self/ns/mnt", F_OK) || access("/proc/self/ns/user", F_OK) ||
        access("/proc/self/ns/pid", F_OK) || access("/proc/self/ns/net", F_OK) ||
        access("/proc/self/ns/ipc", F_OK) || prctl(PR_GET_NO_NEW_PRIVS,0,0,0,0)<0)
        return "isolation";
    if (access(group, X_OK)) return "controller";
    return NULL;
}

// Consume the initial URL before replying so a refused launch never races
// with the worker's first write. No URL or site data in diagnostics.
static int reject(const char code[4]) {
    unsigned char size[4], discard[1024], reply[8] = {0,0,0,4};
    struct timeval timeout = {.tv_sec = 5};
    if (setsockopt(0, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        recv(0, size, 4, MSG_WAITALL) != 4 || size[0] || size[1]) return 1;
    int n = size[2] * 256 + size[3];
    if (n < 1 || n > (int)sizeof(discard) || recv(0, discard, n, MSG_WAITALL) != n) return 1;
    memcpy(reply+4, code, 4);
    (void)send(1, reply, sizeof(reply), MSG_NOSIGNAL);
    return 1;
}

// Constrain the entire WebKit process tree, including its renderers.
static int reserve_memory(unsigned limit) {
    char line[64];
    if (chdir(group)) return -1;
    int fd = open("memory.limit_in_bytes",O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    int len = snprintf(line,sizeof(line),"%u\n",limit*1024*1024);
    int ok = write(fd,line,len)==len;
    close(fd);
    if (!ok) return -1;
    fd = open("cgroup.procs",O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ok = write(fd,"0\n",2)==2;
    close(fd);
    return ok ? 0 : -1;
}

int main(int argc, char **argv) {
    pid_t parent = getppid();
    struct stat info;
    struct rlimit core = {0,0};
    const char *reason = unsupported();
    unsigned available = available_mib();
    unsigned limit = browser_limit(available);
    int compact = available < NORMAL_AVAILABLE;
    if (argc == 2 && !strcmp(argv[1], "--probe")) {
        printf("available_mib=%u limit_mib=%u profile=%s\n", available, reason ? 0 : limit,
               reason ? reason : !limit ? "low-memory" : compact ? "compact" : "normal");
        return 0;
    }
    if (argc != 1 || parent <= 1) return 1;
    if (reason) return reject("KLUN");
    if (!limit) return reject("KLOM");
    const char dir[] = "/var/run/kindle-legado-browser/root";
    if (lstat(dir, &info) || !S_ISDIR(info.st_mode) || info.st_uid || (info.st_mode & 022) ||
        setrlimit(RLIMIT_CORE,&core) || reserve_memory(limit)) return reject("KLUN");
    // A chroot would prevent WebKit from creating its own nested user
    // namespaces. Switch roots only inside our own private mount namespace.
    if (unshare(CLONE_NEWNS) || mount(NULL,"/",NULL,MS_PRIVATE|MS_REC,NULL) ||
        chdir(dir) || syscall(SYS_pivot_root, ".", ".") ||
        umount2(".",MNT_DETACH) || chdir("/")) return failed(__LINE__);
    unsigned long flags = MS_NOSUID | MS_NODEV;
    if (mount("tmpfs","/tmp","tmpfs",flags,"mode=1777,size=24m") ||
        mount("tmpfs","/dev/shm","tmpfs",flags,"mode=1777,size=56m") ||
        mount(NULL,"/",NULL,MS_BIND|MS_REMOUNT|MS_RDONLY|MS_NOSUID|MS_NODEV,NULL))
        return failed(__LINE__);
    for (int i=3; i<1024; ++i) close(i);
    umask(077);
    if (setgroups(0,NULL) || setgid(65534) || setuid(65534) ||
        prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) || prctl(PR_SET_PDEATHSIG,SIGKILL) ||
        getppid()!=parent) return failed(__LINE__);
    char *env[] = {
        "PATH=/usr/bin:/bin", "HOME=/tmp", "LANG=C.UTF-8", "NO_AT_BRIDGE=1",
        "GIO_USE_TLS=gnutls", "GIO_USE_VFS=local", "GSETTINGS_BACKEND=memory",
        "WPE_PLATFORM=headless", "WEBKIT_SKIA_ENABLE_CPU_RENDERING=1",
        "WEBKIT_SKIA_CPU_PAINTING_THREADS=1", "MALLOC_ARENA_MAX=2",
        "MALLOC_MMAP_THRESHOLD_=32768",
        "WEBKIT_USE_SKIA_FOR_COMPOSITION=1", "EGL_PLATFORM=surfaceless",
        "LIBGL_ALWAYS_SOFTWARE=1", "GALLIUM_DRIVER=softpipe",
        "JSC_useJIT=false", compact ? "JSC_forceRAMSize=134217728" : "JSC_forceRAMSize=201326592",
        "OMP_NUM_THREADS=1", NULL
    };
    char *args[] = {"/web-login", compact ? "--compact" : NULL, NULL};
    execve(args[0],args,env);
    return failed(__LINE__);
}
