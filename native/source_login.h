#ifndef KINDLE_LEGADO_SOURCE_LOGIN_H
#define KINDLE_LEGADO_SOURCE_LOGIN_H
#include "worker.h"
#include "eink/eink.h"
#include "input/input.h"
#include "ui/painter.h"

typedef struct kl_login kl_login;
enum { KL_LOGIN_WAIT, KL_LOGIN_CANCEL, KL_LOGIN_SUCCESS, KL_LOGIN_LOGOUT, KL_LOGIN_ANSWER };
const char *kl_source_caption(const char *name, const char *fallback);
kl_login *kl_login_open(const char *program, const char *state, const char *source, const char *title);
kl_login *kl_login_challenge(kl_worker *reader);
int kl_login_event(kl_login *login, int w, int h, const kl_core_event *event);
int kl_login_paint(kl_login *login, kl_core_eink *display, kl_core_font *font);
int kl_login_wait(const kl_login *login);
int kl_login_reading_fd(const kl_login *login);
int kl_login_site_confirmed(const kl_login *login);
void kl_login_close(kl_login **login);
#endif
