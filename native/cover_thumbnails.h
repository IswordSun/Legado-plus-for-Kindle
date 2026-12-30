#ifndef KINDLE_LEGADO_COVER_THUMBNAILS_H
#define KINDLE_LEGADO_COVER_THUMBNAILS_H

#include "cover.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>

// One shelf process owns this private cache under the launcher's runtime lock.
// Leave space for recovery, even on devices with a small /var/local partition.
enum { KL_THUMB_LIMIT = 4 * 1024 * 1024, KL_THUMB_RESERVE = 8 * 1024 * 1024,
       KL_THUMB_COUNT = 128 };
typedef struct {
    size_t bytes, slots;
} kl_thumb_budget;

typedef struct {
    char name[80];
    time_t used;
    size_t bytes;
} kl_thumb_entry;

static int evict_thumb(int fd, kl_thumb_entry *entries, size_t *count, size_t *bytes) {
    size_t oldest = 0;
    for (size_t i = 1; i < *count; ++i)
        if (entries[i].used < entries[oldest].used) oldest = i;
    if (unlinkat(fd, entries[oldest].name, 0)) return -1;
    *bytes -= entries[oldest].bytes;
    entries[oldest] = entries[--*count];
    return 0;
}

static int thumb_filename(const char *name, char *cover) {
    size_t n = strlen(name);
    if (n <= KL_COVER_FILE_CAP || n >= sizeof(((kl_thumb_entry *)0)->name)) return 0;
    memcpy(cover, name, KL_COVER_FILE_CAP - 1);
    cover[KL_COVER_FILE_CAP - 1] = 0;
    if (!kl_cover_name_valid(cover)) return 0;
    const char *p = name + KL_COVER_FILE_CAP - 1;
    if (*p++ != '.') return 0;
    size_t width = strspn(p, "0123456789");
    if (!width || p[width] != 'x') return 0;
    p += width + 1;
    size_t height = strspn(p, "0123456789");
    return height && (!strcmp(p + height, ".0.thm") || !strcmp(p + height, ".1.thm"));
}

// Only scan on a miss when the last reservation has been used. Reclaim a
// batch at a time so a page of new covers doesn't require a scan per book.
static int thumb_cache_prune(kl_thumb_budget *budget, const char *state, const char *dir, size_t need) {
    DIR *d = opendir(dir);
    if (!d) return -1;
    int fd = dirfd(d), ok = 0;
    size_t count = 0, bytes = 0;
    kl_thumb_entry entries[KL_THUMB_COUNT];
    for (;;) {
        errno = 0;
        struct dirent *de = readdir(d);
        if (!de) {
            if (errno) goto done;
            break;
        }
        char cover[KL_COVER_FILE_CAP], source[1024];
        if (!thumb_filename(de->d_name, cover)) continue;
        struct stat st;
        if (fstatat(fd, de->d_name, &st, AT_SYMLINK_NOFOLLOW)) goto done;
        if (!S_ISREG(st.st_mode)) continue;
        uint64_t used = (uint64_t)st.st_blocks * 512;
        if ((uint64_t)st.st_size > used) used = st.st_size;
        if (!used || used > KL_THUMB_LIMIT ||
            (!kl_cover_path(state, cover, source, sizeof(source)) && access(source, F_OK) && errno == ENOENT)) {
            if (unlinkat(fd, de->d_name, 0)) goto done;
            continue;
        }
        if (count == KL_THUMB_COUNT && evict_thumb(fd, entries, &count, &bytes)) goto done;
        kl_thumb_entry *item = &entries[count++];
        strcpy(item->name, de->d_name);
        item->used = st.st_mtime;
        item->bytes = (size_t)used;
        bytes += item->bytes;
    }
    if (bytes + need > KL_THUMB_LIMIT || count == KL_THUMB_COUNT) {
        while (count && (bytes + need > KL_THUMB_LIMIT || bytes > KL_THUMB_LIMIT * 3 / 4 ||
                         count > KL_THUMB_COUNT * 3 / 4))
            if (evict_thumb(fd, entries, &count, &bytes)) goto done;
    }
    budget->bytes = KL_THUMB_LIMIT - bytes;
    budget->slots = KL_THUMB_COUNT - count;
    ok = 1;
done:
    closedir(d);
    return ok ? 0 : -1;
}

static int thumb_cache_reserve(kl_thumb_budget *budget, const char *state, const char *dir, size_t bytes) {
    struct statvfs fs;
    struct stat st;
    if (lstat(dir, &st) || !S_ISDIR(st.st_mode) || statvfs(dir, &fs)) return -1;
    uint64_t block = fs.f_frsize ? fs.f_frsize : fs.f_bsize;
    if (!block || block > KL_THUMB_LIMIT || bytes > KL_THUMB_LIMIT) return -1;
    size_t need = (size_t)((bytes + block - 1) / block * block);
    if (need > KL_THUMB_LIMIT || fs.f_bavail < (KL_THUMB_RESERVE + need + block - 1) / block)
        return -1;
    if ((!budget->slots || budget->bytes < need) && thumb_cache_prune(budget, state, dir, need))
        return -1;
    budget->bytes -= need;
    --budget->slots;
    return 0;
}

typedef struct {
    char magic[8];
    uint64_t ino;
    int64_t size;
    int64_t mtime_sec;
    int64_t mtime_nsec;
    int64_t ctime_sec;
    int64_t ctime_nsec;
    int32_t width;
    int32_t height;
    int32_t local;
    int32_t reserved;
} kl_thumb_header;

static int thumb_cache_path(const char *name, int w, int h, int local, char *out, size_t size) {
    const char *dir = getenv("KL_COVER_THUMB_CACHE");
    if (!dir || !dir[0] || !kl_cover_name_valid(name))
        return -1;
    int n = snprintf(out, size, "%s/%s.%dx%d.%d.thm", dir, name, w, h, local ? 1 : 0);
    return (n > 0 && (size_t)n < size) ? 0 : -1;
}

static uint8_t *thumb_cache_load(const char *name, const struct stat *info, int w, int h, int local) {
    char path[1200];
    if (thumb_cache_path(name, w, h, local, path, sizeof(path))) return NULL;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return NULL;
    FILE *fp = fdopen(fd, "rb");
    if (!fp) { close(fd); return NULL; }
    size_t bytes = (size_t)w * h;
    struct stat st;
    if (fstat(fileno(fp), &st) || !S_ISREG(st.st_mode) || st.st_size != (off_t)(sizeof(kl_thumb_header) + bytes)) {
        fclose(fp);
        return NULL;
    }
    kl_thumb_header hdr;
    if (fread(&hdr, 1, sizeof(hdr), fp) != sizeof(hdr) ||
        memcmp(hdr.magic, "KLTHM01", 8) != 0 ||
        hdr.size != (int64_t)info->st_size ||
        hdr.mtime_sec != (int64_t)info->st_mtim.tv_sec ||
        hdr.mtime_nsec != (int64_t)info->st_mtim.tv_nsec ||
        hdr.width != w || hdr.height != h || hdr.local != (local ? 1 : 0)) {
        fclose(fp);
        return NULL;
    }
    uint8_t *pixels = malloc(bytes);
    if (!pixels) {
        fclose(fp);
        return NULL;
    }
    if (fread(pixels, 1, bytes, fp) != bytes) {
        free(pixels);
        fclose(fp);
        return NULL;
    }
    // Touch at most once per day on e-ink devices.
    if (difftime(time(NULL), st.st_mtime) > 86400) (void)futimens(fd, NULL);
    fclose(fp);
    return pixels;
}

static void thumb_cache_save(kl_thumb_budget *budget, const char *state, const char *name,
                             const struct stat *info, int w, int h, int local, const uint8_t *pixels) {
    const char *dir = getenv("KL_COVER_THUMB_CACHE");
    if (!dir || !dir[0]) return;
    if (mkdir(dir, 0700) && errno != EEXIST) return;
    char path[1200], tmp[1240];
    if (thumb_cache_path(name, w, h, local, path, sizeof(path))) return;
    size_t bytes = (size_t)w * h;
    if (thumb_cache_reserve(budget, state, dir, sizeof(kl_thumb_header) + bytes)) return;
    // Single writer. A crashed write cannot accumulate one temp file per PID.
    int tn = snprintf(tmp, sizeof(tmp), "%s/.thumbnail.tmp", dir);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp)) return;
    unlink(tmp);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0) return;
    FILE *fp = fdopen(fd, "wb");
    if (!fp) { close(fd); unlink(tmp); return; }
    kl_thumb_header hdr;
    memset(&hdr, 0, sizeof(hdr));
    memcpy(hdr.magic, "KLTHM01", 8);
    hdr.ino = (uint64_t)info->st_ino;
    hdr.size = (int64_t)info->st_size;
    hdr.mtime_sec = (int64_t)info->st_mtim.tv_sec;
    hdr.mtime_nsec = (int64_t)info->st_mtim.tv_nsec;
    hdr.ctime_sec = (int64_t)info->st_ctim.tv_sec;
    hdr.ctime_nsec = (int64_t)info->st_ctim.tv_nsec;
    hdr.width = w;
    hdr.height = h;
    hdr.local = local ? 1 : 0;
    int ok = fwrite(&hdr, 1, sizeof(hdr), fp) == sizeof(hdr) &&
             fwrite(pixels, 1, bytes, fp) == bytes;
    if (fclose(fp) != 0) ok = 0;
    if (!ok || rename(tmp, path)) unlink(tmp);
}

#endif
