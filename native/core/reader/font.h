#ifndef KL_CORE_READER_FONT_H
#define KL_CORE_READER_FONT_H
#include <stddef.h>
#include <stdint.h>
typedef struct kl_core_font kl_core_font;
kl_core_font *kl_core_font_open(const char *path, unsigned px);
/* Optional page-provided glyphs. Scoped to the body, never the UI. */
int kl_core_font_web(kl_core_font *f, const char *path);
int kl_core_font_copy_web(kl_core_font *to, const kl_core_font *from);
/* Explicit primary-only face for a caller constructing a separate font stack. */
kl_core_font *kl_core_font_open_plain(const char *path,unsigned px);
/* Installed fonts/noto, or KL_CORE_FONT_FALLBACK_DIR set before the first font is
   opened. Discovery is once per process; faces themselves remain lazy. */
const char *kl_core_font_fallback_directory(void);
int kl_core_font_fallback_complete(void);
/* Immutable metadata identity of this process's default stack for layout
   caches. Reuses discovery; no file scan or font-content hash on each call.
   NULL means the bounded identity could not be represented. */
const char *kl_core_font_fallback_identity(void);
/* Register lazy outline fallbacks in order. The four standard faces may be
   followed by optional CJK-Fallback.ttf and HanaMinB.ttf, then the bundled
   supplementary Han subset. Unusable files are
   skipped on first lookup; the primary face still supplies line metrics.
   Adding a face invalidates cached glyphs and advances. */
int kl_core_font_add_fallback(kl_core_font *font,const char *path);
void kl_core_font_close(kl_core_font *font);
int kl_core_font_size(kl_core_font *font, unsigned px);
/* Synthetic outline emboldening, 0 (normal) through 6. Clears glyph cache. */
int kl_core_font_weight(kl_core_font *font,unsigned weight);
int kl_core_font_has_primary(const kl_core_font *font,uint32_t cp);
/* Include lazy fallbacks, without treating the replacement '?' as a match. */
int kl_core_font_has_glyph(kl_core_font *font,uint32_t cp);
void kl_core_font_italic(kl_core_font *font,int enabled);
/* Publisher bold thickens the outline while keeping the measured advance. */
void kl_core_font_publisher_bold(kl_core_font *font,int enabled);
int kl_core_font_is_publisher_bold(const kl_core_font *font);
unsigned kl_core_font_current_weight(const kl_core_font *font);
unsigned kl_core_font_current_size(const kl_core_font *font);
int kl_core_font_advance(void *font, uint32_t cp);
int kl_core_font_ascender(const kl_core_font *font);
int kl_core_font_height(const kl_core_font *font);
int kl_core_font_text_height(const kl_core_font *font);
/* Ink bounds relative to the glyph origin and baseline; uses the glyph cache. */
int kl_core_font_bounds(kl_core_font *font,uint32_t cp,int *left,int *top,int *width,int *height);
size_t kl_core_font_cache_bytes(const kl_core_font *font);
// Black antialiased glyph on a gray canvas, coordinates relative to baseline.
int kl_core_font_draw(kl_core_font *font, uint32_t cp, uint8_t *canvas,
                 int width, int height, int stride, int x, int baseline);
int kl_core_font_draw_gray(kl_core_font *font,uint32_t cp,uint8_t *canvas,
                      int width,int height,int stride,int x,int baseline,uint8_t gray);
/* Clockwise glyph with horizontal advance running down the screen. */
int kl_core_font_draw_sideways(kl_core_font *font,uint32_t cp,uint8_t *canvas,
                      int width,int height,int stride,int baseline_x,int y,uint8_t gray);
#endif
