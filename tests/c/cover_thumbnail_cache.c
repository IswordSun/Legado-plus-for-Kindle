#define _POSIX_C_SOURCE 200809L
#undef NDEBUG
#include <assert.h>
#include <sys/statvfs.h>
#include <sys/stat.h>

static int low_space;
static int test_space(const char *path, struct statvfs *fs) {
    if (statvfs(path, fs)) return -1;
    if (low_space) fs->f_bavail = 8 * 1024 * 1024 / fs->f_frsize;
    return 0;
}

#define statvfs(path, fs) test_space(path, fs)
#include "shelf/cover_thumbnails.h"

static size_t check_limit(void) {
    DIR *d = opendir("cache");
    assert(d);
    size_t total = 0, count = 0;
    struct dirent *de;
    while ((de = readdir(d))) {
        if (!strstr(de->d_name, ".thm")) continue;
        struct stat st;
        assert(!fstatat(dirfd(d), de->d_name, &st, AT_SYMLINK_NOFOLLOW));
        total += st.st_blocks * 512;
        count++;
    }
    closedir(d);
    assert(count <= KL_THUMB_COUNT && total <= KL_THUMB_LIMIT);
    return total;
}

int main(void) {
    static const int sizes[][2] = {{300, 420}, {224, 315}, {172, 241}};
    static uint8_t pixels[300 * 420];
    kl_thumb_budget budget = {0};
    assert(!setenv("KL_COVER_THUMB_CACHE", "cache", 1));
    assert(!mkdir("covers", 0700));
    int fd = open("image", O_CREAT | O_WRONLY, 0600);
    assert(fd >= 0 && write(fd, "example", 7) == 7 && !close(fd));
    struct stat info;
    assert(!stat("image", &info));
    char name[KL_COVER_FILE_CAP], src[128], last[160];
    for (int i = 0; i < 300; ++i) {
        snprintf(name, sizeof(name), "%032x.img", i);
        assert(!kl_cover_path(".", name, src, sizeof(src)));
        assert(!link("image", src));
        for (size_t j = 0; j < 3; ++j) {
            int w = sizes[j][0], h = sizes[j][1];
            pixels[0] = (uint8_t)i;
            thumb_cache_save(&budget, ".", name, &info, w, h, 1, pixels);
            uint8_t *readback = thumb_cache_load(name, &info, w, h, 1);
            assert(readback && !memcmp(readback, pixels, (size_t)w * h));
            free(readback);
        }
        if (i % 30 == 0) check_limit();
    }
    size_t total = check_limit();
    assert(!thumb_cache_path(name, 172, 241, 1, last, sizeof(last)));
    struct stat changed = info;
    changed.st_size++;
    assert(!thumb_cache_load(name, &changed, 172, 241, 1));
    low_space = 1;
    thumb_cache_save(&budget, ".", name, &info, 10, 10, 1, pixels);
    assert(!thumb_cache_load(name, &info, 10, 10, 1));
    low_space = 0;
    assert(!unlink(src));
    assert(!link("image", "cache/unrelated.txt"));
    budget = (kl_thumb_budget){0};
    assert(!thumb_cache_reserve(&budget, ".", "cache", 100));
    assert(access(last, F_OK) && !access("cache/unrelated.txt", F_OK));
    printf("900 reads and writes, %zu bytes on disk; stale, missing and low-space checks passed\n", total);
}
