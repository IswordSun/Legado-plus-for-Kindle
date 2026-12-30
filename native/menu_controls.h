#ifndef KINDLE_LEGADO_MENU_CONTROLS_H
#define KINDLE_LEGADO_MENU_CONTROLS_H

#include "display.h"

#define KL_MENU_BACK "‹ 返回"

/* The entire leading edge is tappable, including the space outside the pill.
   Use this same rectangle for drawing and hit-testing, even in bottom sheets. */
static inline kl_core_ui_box kl_menu_back_box(int scale, int top, int height) {
    return (kl_core_ui_box){0, top, kl_core_ui_unit(scale, 238), height};
}

static inline kl_core_ui_box kl_menu_title_box(int width, kl_core_ui_box back, int right) {
    int side = back.x + back.w;
    if (right > side) side = right;
    return (kl_core_ui_box){side, back.y, width - 2 * side, back.h};
}

static inline int kl_menu_heading(painter *p, int scale, kl_core_ui_box back,
                                  const char *title, const char *action) {
    unsigned previous = kl_core_font_current_size(p->font);
    int failed = 0;
    if (action) {
        int pad = kl_core_ui_unit(scale, 36), height = kl_core_ui_unit(scale, 74);
        if (height > back.h - kl_core_ui_unit(scale, 10)) height = back.h - kl_core_ui_unit(scale, 10);
        kl_core_ui_box pill = {back.x + pad, back.y + (back.h - height) / 2,
                               back.w - pad - kl_core_ui_unit(scale, 16), height};
        rounded(p, pill, height / 2, 233);
        failed = kl_core_font_size(p->font, kl_core_ui_text_size(scale, 33)) || label(p, pill, action, 1, 0);
    }
    if (!failed && title) {
        kl_core_ui_box box = kl_menu_title_box(p->w, back, 0);
        failed = kl_core_font_size(p->font, kl_core_ui_text_size(scale, 39)) ||
                 kl_ellipsized_label(p, box, title, 1, 0);
    }
    if (previous && kl_core_font_size(p->font, previous)) return -1;
    return failed ? -1 : 0;
}

static inline kl_core_ui_box kl_switch_box(kl_core_ui_box row, int w) {
    int height = row.h * 5 / 8, max = kl_core_ui_unit(w, 52);
    if (height > max) height = max;
    return (kl_core_ui_box){row.x + row.w - 2 * height, row.y + (row.h - height) / 2, 2 * height, height};
}

static inline void kl_draw_switch(painter *p, kl_core_ui_box track, int value) {
    int inset = track.h / 7, thumb = track.h - 2 * inset;
    if (value >= 0) {
        rounded(p, track, track.h / 2, value ? 15 : 200);
        int x = track.x + (value ? track.w - thumb - inset : inset);
        kl_core_ui_box knob = {x, track.y + inset, thumb, thumb};
        if (value) rounded(p, knob, thumb / 2, 255);
        else outline(p, knob, thumb / 2, 148);
    } else {
        outline(p, track, track.h / 2, 218);
        int dot = track.h / 6, center = track.x + track.w / 2;
        rounded(p, (kl_core_ui_box){center - dot / 2, track.y + (track.h - dot) / 2, dot, dot}, dot / 2, 169);
    }
}

#endif
