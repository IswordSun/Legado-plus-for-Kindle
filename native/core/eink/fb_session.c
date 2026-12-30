#define _POSIX_C_SOURCE 200809L
/* Recover framebuffer panning and snapshot/restore the active visible page
   before the stock framework takes the screen. Run only while framework is
   stopped or paused, via kindle-session.sh. */
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

struct fb_snap_hdr {
    char magic[8]; /* "KLSNAP1\0" */
    uint32_t xres;
    uint32_t yres;
    uint32_t line_length;
    uint32_t bpp;
    uint32_t xoffset;
    uint32_t yoffset;
    uint32_t data_bytes;
    uint32_t flags;
};

static int write_all(int fd, const uint8_t *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        off += (size_t)n;
    }
    return 0;
}

static int read_all(int fd, uint8_t *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = read(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        off += (size_t)n;
    }
    return 0;
}

static int fb_page_layout(int fd, const struct fb_var_screeninfo *v,
                          struct fb_fix_screeninfo *f,
                          size_t *map_len, size_t *page_off, size_t *page_bytes) {
    if (ioctl(fd, FBIOGET_FSCREENINFO, f) < 0) return -1;
    if (!v->xres || !v->yres || !f->line_length || v->bits_per_pixel < 8 ||
        (v->bits_per_pixel % 8) != 0)
        return -1;
    if ((uint64_t)f->line_length < (uint64_t)v->xres * (uint64_t)(v->bits_per_pixel / 8))
        return -1;
    if (v->xoffset != 0 &&
        (v->xres_virtual < v->xres || (uint64_t)v->xoffset + v->xres > v->xres_virtual))
        return -1;
    uint64_t yvirt = v->yres_virtual >= v->yres ? (uint64_t)v->yres_virtual : (uint64_t)v->yres;
    uint64_t want = (uint64_t)f->line_length * yvirt;
    uint64_t len = (f->smem_len && (uint64_t)f->smem_len < want) ? (uint64_t)f->smem_len : want;
    uint64_t pbytes = (uint64_t)f->line_length * (uint64_t)v->yres;
    uint64_t poff = (uint64_t)v->yoffset * (uint64_t)f->line_length;
    if (pbytes == 0 || pbytes > 64u * 1024u * 1024u || len == 0 || len > SIZE_MAX ||
        poff > len || pbytes > len - poff)
        return -1;
    *map_len = (size_t)len;
    *page_off = (size_t)poff;
    *page_bytes = (size_t)pbytes;
    return 0;
}

static int fb_snap(int fd, const struct fb_var_screeninfo *v, const char *out_path) {
    struct fb_fix_screeninfo f;
    size_t map_len = 0, page_off = 0, page_bytes = 0;
    if (fb_page_layout(fd, v, &f, &map_len, &page_off, &page_bytes) < 0) return 1;
    char temp[1024];
    int n = snprintf(temp, sizeof(temp), "%s.new", out_path);
    if (n < 0 || (size_t)n >= sizeof(temp)) return 1;

    uint8_t *mm = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mm == MAP_FAILED) return 1;
    size_t chunk_cap = 262144;
    uint8_t *buf = malloc(chunk_cap);
    if (!buf) {
        munmap(mm, map_len);
        return 1;
    }

    int out = open(temp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (out < 0) {
        free(buf);
        munmap(mm, map_len);
        return 1;
    }

    struct fb_snap_hdr hdr;
    memset(&hdr, 0, sizeof(hdr));
    memcpy(hdr.magic, "KLSNAP1", 8);
    hdr.xres = v->xres;
    hdr.yres = v->yres;
    hdr.line_length = f.line_length;
    hdr.bpp = v->bits_per_pixel;
    hdr.xoffset = v->xoffset;
    hdr.yoffset = v->yoffset;
    hdr.data_bytes = (uint32_t)page_bytes;
    hdr.flags = 0;

    int rc = 1;
    int good = write_all(out, (const uint8_t *)&hdr, sizeof(hdr)) == 0;
    for (size_t off = 0; good && off < page_bytes; ) {
        size_t chunk = page_bytes - off;
        if (chunk > chunk_cap) chunk = chunk_cap;
        memcpy(buf, mm + page_off + off, chunk);
        if (write_all(out, buf, chunk) < 0) good = 0;
        off += chunk;
    }
    if (close(out) != 0) good = 0;
    if (!good || rename(temp, out_path) != 0) {
        unlink(temp);
    } else {
        printf("FB snap page=%u,%u bytes=%zu\n", v->xoffset, v->yoffset, page_bytes);
        rc = 0;
    }
    free(buf);
    munmap(mm, map_len);
    return rc;
}

static int fb_restore_frame(int fd, const struct fb_var_screeninfo *v, const char *in_path) {
    int in = open(in_path, O_RDONLY | O_NOFOLLOW);
    if (in < 0) return 1;
    struct stat st;
    if (fstat(in, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size < (off_t)sizeof(struct fb_snap_hdr)) {
        close(in);
        return 1;
    }
    struct fb_snap_hdr hdr;
    if (read_all(in, (uint8_t *)&hdr, sizeof(hdr)) < 0 ||
        memcmp(hdr.magic, "KLSNAP1", 8) != 0 || hdr.flags != 0) {
        close(in);
        return 1;
    }
    struct fb_fix_screeninfo f;
    size_t map_len = 0, page_off = 0, page_bytes = 0;
    if (fb_page_layout(fd, v, &f, &map_len, &page_off, &page_bytes) < 0) {
        close(in);
        return 1;
    }
    if (hdr.xres != v->xres || hdr.yres != v->yres || hdr.line_length != f.line_length ||
        hdr.bpp != v->bits_per_pixel || hdr.xoffset != v->xoffset || hdr.yoffset != v->yoffset ||
        hdr.data_bytes != page_bytes ||
        (uint64_t)st.st_size != (uint64_t)sizeof(hdr) + (uint64_t)hdr.data_bytes) {
        close(in);
        return 1;
    }
    uint8_t *mm = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mm == MAP_FAILED) {
        close(in);
        return 1;
    }
    size_t chunk_cap = 262144;
    uint8_t *buf = malloc(chunk_cap);
    if (!buf) {
        munmap(mm, map_len);
        close(in);
        return 1;
    }
    int rc = 0;
    for (size_t off = 0; off < page_bytes; ) {
        size_t chunk = page_bytes - off;
        if (chunk > chunk_cap) chunk = chunk_cap;
        if (read_all(in, buf, chunk) < 0) {
            rc = 1;
            break;
        }
        memcpy(mm + page_off + off, buf, chunk);
        off += chunk;
    }
    if (rc == 0)
        printf("FB frame restored page=%u,%u bytes=%zu\n", hdr.xoffset, hdr.yoffset, page_bytes);
    free(buf);
    munmap(mm, map_len);
    close(in);
    return rc;
}

int main(int argc,char **argv) {
    int repair=argc==1 && strstr(argv[0],"home_repair")!=NULL;
    if(!repair && argc!=3) return 2;
    const char *fb_path = getenv("KL_CORE_FRAMEBUFFER");
    if(!fb_path || !*fb_path) fb_path = "/dev/fb0";
    int fd=open(fb_path,O_RDWR); if(fd<0) return 1;
    struct fb_var_screeninfo v; int rc=1;
    if(ioctl(fd,FBIOGET_VSCREENINFO,&v)<0) goto done;
    if(repair) {
        printf("FB repair offsets before=%u,%u\n",v.xoffset,v.yoffset);
        v.xoffset=v.yoffset=0;
        if(ioctl(fd,FBIOPAN_DISPLAY,&v)<0) goto done;
        if(ioctl(fd,FBIOGET_VSCREENINFO,&v)<0 || v.xoffset || v.yoffset) goto done;
        puts("FB stock base viewport selected");
    } else if(!strcmp(argv[1],"prepare")) {
        char temp[1024]; int n=snprintf(temp,sizeof(temp),"%s.new",argv[2]);
        if(n<0 || (size_t)n>=sizeof(temp)) goto done;
        int state=open(temp,O_WRONLY|O_CREAT|O_EXCL,0600); if(state<0) goto done;
        FILE *f=fdopen(state,"w"); if(!f) { close(state); unlink(temp); goto done; }
        int good=fprintf(f,"WRFB1 %u %u %u %u %u %u %u\n",v.xres,v.yres,v.xres_virtual,v.yres_virtual,
                         v.bits_per_pixel,v.xoffset,v.yoffset)>0 && !fflush(f) && !fsync(state);
        if(fclose(f)) good=0;
        if(!good || rename(temp,argv[2])) { unlink(temp); goto done; }
        printf("FB offsets saved=%u,%u\n",v.xoffset,v.yoffset);
    } else if(!strcmp(argv[1],"restore")) {
        unsigned x,y,xv,yv,bpp,xo,yo; char magic[16];
        FILE *f=fopen(argv[2],"r"); if(!f) goto done;
        int good=fscanf(f,"%15s %u %u %u %u %u %u %u",magic,&x,&y,&xv,&yv,&bpp,&xo,&yo)==8;
        char tail[2]; if(fscanf(f,"%1s",tail)==1) good=0;
        fclose(f);
        if(!good || strcmp(magic,"WRFB1") || x!=v.xres || y!=v.yres || xv!=v.xres_virtual ||
           yv!=v.yres_virtual || bpp!=v.bits_per_pixel || (uint64_t)xo+x>xv || (uint64_t)yo+y>yv) goto done;
        /* MTK may reject PAN entirely. The initial read is sufficient when
           the recorded viewport is already selected; never ignore a mismatch. */
        if(v.xoffset!=xo || v.yoffset!=yo) {
            v.xoffset=xo; v.yoffset=yo;
            if(ioctl(fd,FBIOPAN_DISPLAY,&v)<0 || ioctl(fd,FBIOGET_VSCREENINFO,&v)<0 || v.xoffset!=xo || v.yoffset!=yo) goto done;
        }
        printf("FB offsets restored=%u,%u\n",xo,yo);
    } else if(!strcmp(argv[1],"snap")) {
        rc = fb_snap(fd, &v, argv[2]);
        goto done_quiet;
    } else if(!strcmp(argv[1],"restore-frame")) {
        rc = fb_restore_frame(fd, &v, argv[2]);
        goto done_quiet;
    } else { rc=2; goto done; }
    rc=0;
done:
    if(rc==1) perror("FB session recovery");
done_quiet:
    if(rc==1 && argc==3 && (!strcmp(argv[1],"snap") || !strcmp(argv[1],"restore-frame"))) perror("FB session frame");
    close(fd); return rc;
}
