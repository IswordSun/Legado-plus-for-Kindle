// One ephemeral WPE session for a user-initiated HTTPS login.
#include <wpe/webkit.h>
#include <wpe/wpe-platform.h>
#include <wpe/headless/wpe-headless.h>
#include <libsoup/soup.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <unistd.h>
#include <string.h>
#include <stdint.h>

enum { WIDTH=600, HEIGHT=720 };
// Logical viewport and IPC coordinates are constant. Smaller backing surfaces
// reduce the renderer's tiles and RGBA snapshots without changing CSS layout.
static int surface_width=WIDTH, surface_height=HEIGHT;
static WebKitWebView *web;
static WPEView *view;
static GUri *site;

static WebKitCookieManager *manager;
static GList *preflight;
static int input_fd, output_fd;
static guint8 frame[8 + WIDTH*HEIGHT];
static gboolean first = TRUE, loaded, pending, interacted;
static gboolean dirty = TRUE;
static gint64 last_snapshot_us;

// The worker supplies the URL and input through a private socket. stdout
// belongs to the protocol, never to console.log or diagnostic messages.
static void exact(int fd, void *buffer, size_t size) {
    unsigned char *p = buffer;
    while (size) {
        ssize_t n = fd == input_fd ? read(fd, p, size) : write(fd, p, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) _exit(1);
        p += n;
        size -= n;
    }
}

static void receive(char *buffer, size_t capacity) {
    guint32 n;
    exact(input_fd, &n, sizeof(n));
    n = GUINT32_FROM_BE(n);
    if (!n || n >= capacity) _exit(1);
    exact(input_fd, buffer, n);
    buffer[n] = 0;
    if (!g_utf8_validate(buffer, n, NULL)) _exit(1);
}

static void send_packet(void *bytes, size_t length) {
    guint32 n = GUINT32_TO_BE(length);
    exact(output_fd, &n, sizeof(n));
    exact(output_fd, bytes, length);
}

static gboolean same_site(const char *url) {
    GUri *u = url ? g_uri_parse(url, G_URI_FLAGS_SCHEME_NORMALIZE, NULL) : NULL;
    if (!u) return FALSE;
    gboolean match = !g_uri_get_userinfo(u) && g_uri_get_host(u) &&
        !g_ascii_strcasecmp(g_uri_get_scheme(u), "https") &&
        !g_ascii_strcasecmp(g_uri_get_host(site), g_uri_get_host(u)) &&
        g_uri_get_port(site) == g_uri_get_port(u);
    g_uri_unref(u);
    return match;
}

static gboolean policy(WebKitWebView *page, WebKitPolicyDecision *decision,
                       WebKitPolicyDecisionType type, void *user) {
    if (type == WEBKIT_POLICY_DECISION_TYPE_RESPONSE) {
        WebKitResponsePolicyDecision *response = WEBKIT_RESPONSE_POLICY_DECISION(decision);
        const char *url = webkit_uri_request_get_uri(webkit_response_policy_decision_get_request(response));
        if (webkit_response_policy_decision_is_mime_type_supported(response) &&
            (!webkit_response_policy_decision_is_main_frame_main_resource(response) || same_site(url)))
            return FALSE;
    } else if (type == WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION) {
        WebKitNavigationAction *action = webkit_navigation_policy_decision_get_navigation_action(
            WEBKIT_NAVIGATION_POLICY_DECISION(decision));
        if (same_site(webkit_uri_request_get_uri(webkit_navigation_action_get_request(action))))
            return FALSE;
    }
    webkit_policy_decision_ignore(decision);
    return TRUE;
}

static gboolean deny(WebKitWebView *page, WebKitPermissionRequest *request, void *user) {
    webkit_permission_request_deny(request);
    return TRUE;
}

static gboolean deny_files(WebKitWebView *page, WebKitFileChooserRequest *request, void *user) {
    webkit_file_chooser_request_cancel(request);
    return TRUE;
}

static gboolean unchanged(SoupCookie *cookie) {
    for (GList *n = preflight; n; n = n->next) {
        SoupCookie *old = n->data;
        if (soup_cookie_equal(cookie, old) &&
            !g_strcmp0(soup_cookie_get_domain(cookie), soup_cookie_get_domain(old)) &&
            !g_strcmp0(soup_cookie_get_path(cookie), soup_cookie_get_path(old))) return TRUE;
    }
    return FALSE;
}

static void confirmed(GObject *object, GAsyncResult *result, gpointer data) {
    if (!same_site(webkit_web_view_get_uri(web))) _exit(1);
    GList *cookies = webkit_cookie_manager_get_all_cookies_finish(manager, result, NULL);
    GString *out = g_string_new("KLC1");
    // This manager belongs solely to this new, ephemeral login. Never access
    // another browser profile, and never share third-party cookies.
    for (GList *node = cookies; node; node = node->next) {
        SoupCookie *cookie = node->data;
        if (!soup_cookie_domain_matches(cookie, g_uri_get_host(site)) || unchanged(cookie)) continue;
        if (!*soup_cookie_get_value(cookie)) continue;
        char *header = soup_cookie_to_set_cookie_header(cookie);
        if (!header || strpbrk(header, "\r\n") || strlen(header) > 4096 ||
            out->len + strlen(header) + 1 > 65536) _exit(1);
        g_string_append(out, header);
        g_string_append_c(out, '\n');
        g_free(header);
    }
    g_list_free_full(cookies, (GDestroyNotify)soup_cookie_free);
    g_list_free_full(preflight, (GDestroyNotify)soup_cookie_free);
    send_packet(out->str, out->len);
    _exit(0);
}

static void emit(WPEEvent *event) {
    if (!event) _exit(1);
    wpe_view_event(view, event);
    wpe_event_unref(event);
}

static gboolean paint(gpointer data);

static void rendered(WPEView *sender, WPEBuffer *buffer, gpointer user) {
    dirty = TRUE;
}

static gboolean input(gint fd, GIOCondition condition, gpointer user) {
    if (!(condition & G_IO_IN) || !same_site(webkit_web_view_get_uri(web))) _exit(1);
    char command[1030];
    receive(command, sizeof(command));
    int x, y;
    gint64 now = g_get_monotonic_time();
    guint32 time = now / 1000;
    if (!strcmp(command, "done")) {
        if (!interacted || !loaded) _exit(1);
        webkit_cookie_manager_get_all_cookies(manager, NULL, confirmed, NULL);
        return G_SOURCE_REMOVE;
    } else if (sscanf(command, "tap %d %d", &x, &y) == 2 &&
               x >= 0 && x < WIDTH && y >= 0 && y < HEIGHT) {
        interacted = TRUE;
        x = x * surface_width / WIDTH;
        y = y * surface_height / HEIGHT;
        wpe_view_focus_in(view);
        emit(wpe_event_pointer_button_new(WPE_EVENT_POINTER_DOWN, view, WPE_INPUT_SOURCE_MOUSE,
                                           time, WPE_MODIFIER_POINTER_BUTTON1, 1, x, y, 1));
        emit(wpe_event_pointer_button_new(WPE_EVENT_POINTER_UP, view, WPE_INPUT_SOURCE_MOUSE,
                                           time + 1, 0, 1, x, y, 0));
    } else if (!strncmp(command, "text ", 5)) {
        // Use WebKit's own editor for the focused field. No generated JS,
        // clipboard access, logging, or source-script access to input.
        webkit_web_view_execute_editing_command_with_argument(web, "InsertText", command + 5);
    } else if (sscanf(command, "scroll %d", &y) == 1 && (y == 320 || y == -320)) {
        emit(wpe_event_scroll_new(view, WPE_INPUT_SOURCE_TOUCHPAD, time, 0, 0,
                                   -y * surface_height / HEIGHT, TRUE, FALSE,
                                   surface_width/2, surface_height/2));
    } else if (!strcmp(command, "poll")) {
        // Leave room for the UI's 1.5 s poll interval and the paint delay
        // so a missed render notification gets a fresh snapshot within 6 s.
        if (!first && loaded && !dirty && now - last_snapshot_us < 4 * G_USEC_PER_SEC) {
            guint8 unchanged_frame[8] = "KLB1";
            send_packet(unchanged_frame, sizeof(unchanged_frame));
            return G_SOURCE_CONTINUE;
        }
    } else _exit(1);
    explicit_bzero(command, sizeof(command));
    pending = TRUE;
    g_timeout_add(125, paint, NULL);
    return G_SOURCE_REMOVE;
}

static void begin_input(GObject *object, GAsyncResult *result, gpointer data) {
    GError *error = NULL;
    preflight = webkit_cookie_manager_get_all_cookies_finish(manager, result, &error);
    if (error) _exit(1);
    g_unix_fd_add(input_fd, G_IO_IN | G_IO_HUP | G_IO_ERR, input, NULL);
}

static void snapshot(GObject *object, GAsyncResult *result, gpointer user) {
    WebKitImage *image = webkit_web_view_get_snapshot_finish(web, result, NULL);
    if (!image || (int)webkit_image_get_width(image) != surface_width ||
        (int)webkit_image_get_height(image) != surface_height) _exit(1);
    GBytes *pixels = webkit_image_as_bytes(image);
    gsize size;
    const guint8 *data = g_bytes_get_data(pixels, &size);
    gsize stride = webkit_image_get_stride(image);
    if (stride < (gsize)surface_width*4 || stride > size / surface_height) _exit(1);
    gboolean changed = first;
    for (int y = 0; y < HEIGHT; ++y) {
        const guint8 *row = data + (y * surface_height / HEIGHT) * stride;
        for (int x = 0; x < WIDTH; ++x) {
            const guint8 *p = row + 4 * (x * surface_width / WIDTH);
            guint8 value = (p[0]*29 + p[1]*150 + p[2]*77 + 128) >> 8;
            guint8 *old = &frame[8 + y*WIDTH + x];
            changed |= value != *old;
            *old = value;
        }
    }
    // webkit_image_as_bytes() borrows the bytes from image.
    g_object_unref(image);
    memcpy(frame, "KLB1", 4);
    guint16 dimensions[] = { GUINT16_TO_BE(changed ? WIDTH : 0),
                            GUINT16_TO_BE(changed ? HEIGHT : 0) };
    memcpy(frame+4, dimensions, sizeof(dimensions));
    send_packet(frame, changed ? sizeof(frame) : 8);
    if (first) {
        first = FALSE;
        webkit_cookie_manager_get_all_cookies(manager, NULL, begin_input, NULL);
    } else {
        g_unix_fd_add(input_fd, G_IO_IN | G_IO_HUP | G_IO_ERR, input, NULL);
    }
}

static gboolean paint(gpointer data) {
    if (!loaded || !pending) return G_SOURCE_REMOVE;
    if (!same_site(webkit_web_view_get_uri(web))) _exit(1);
    pending = FALSE;
    // Keep render notifications that arrive while this snapshot is in flight.
    dirty = FALSE;
    last_snapshot_us = g_get_monotonic_time();
    webkit_web_view_get_snapshot(web, WEBKIT_SNAPSHOT_REGION_VISIBLE,
        WEBKIT_SNAPSHOT_OPTIONS_NONE, NULL, snapshot, NULL);
    return G_SOURCE_REMOVE;
}

static void load(WebKitWebView *page, WebKitLoadEvent event, void *user) {
    dirty = TRUE;
    if (event == WEBKIT_LOAD_STARTED) loaded = FALSE;
    if (event == WEBKIT_LOAD_COMMITTED || event == WEBKIT_LOAD_FINISHED) {
        loaded = TRUE;
        // Large script bundles and delayed images can postpone FINISHED.
        if (pending) g_timeout_add(event == WEBKIT_LOAD_FINISHED ? 180 : 1700, paint, NULL);
    }
}

static gboolean failure(WebKitWebView *page, WebKitLoadEvent event, const char *uri,
                        GError *error, void *user) {
    if (g_error_matches(error, WEBKIT_NETWORK_ERROR, WEBKIT_NETWORK_ERROR_CANCELLED)) return FALSE;
    fprintf(stderr, "browser load failed (%d)\n", error->code);
    _exit(1);
}

static void terminated(WebKitWebView *page, WebKitWebProcessTerminationReason why, void *user) {
    _exit(1);
}

int main(int argc, char **argv) {
    gboolean compact = argc == 2 && !strcmp(argv[1], "--compact");
    if (compact) {
        surface_width = 480;
        surface_height = 576;
    }
    // Never give the web and network subprocesses the worker's socket.
    input_fd = fcntl(STDIN_FILENO, F_DUPFD_CLOEXEC, 3);
    output_fd = fcntl(STDOUT_FILENO, F_DUPFD_CLOEXEC, 3);
    int sink = open("/dev/null", O_RDWR | O_CLOEXEC);
    if (input_fd < 0 || output_fd < 0 || sink < 0 ||
        dup2(sink, STDIN_FILENO) < 0 || dup2(sink, STDOUT_FILENO) < 0) return 1;
    close(sink);
    char target[1025];
    receive(target, sizeof(target));
    site = g_uri_parse(target, G_URI_FLAGS_SCHEME_NORMALIZE, NULL);
    if (!site || !g_uri_get_host(site) || !same_site(target)) return 1;
    WPEDisplay *display = wpe_display_headless_new();
    if (!wpe_display_connect(display, NULL)) return 1;
    WebKitMemoryPressureSettings *pressure = webkit_memory_pressure_settings_new();
    // Network and page processes have independent reclamation thresholds.
    // Install the network policy before creating the first context/session.
    webkit_memory_pressure_settings_set_memory_limit(pressure, 96);
    webkit_memory_pressure_settings_set_poll_interval(pressure, 2.0);
    webkit_network_session_set_memory_pressure_settings(pressure);
    webkit_memory_pressure_settings_free(pressure);
    pressure = webkit_memory_pressure_settings_new();
    webkit_memory_pressure_settings_set_memory_limit(pressure, compact ? 144 : 180);
    webkit_memory_pressure_settings_set_poll_interval(pressure, 1.0);
    WebKitWebContext *context = g_object_new(WEBKIT_TYPE_WEB_CONTEXT,
                                             "memory-pressure-settings", pressure, NULL);
    webkit_memory_pressure_settings_free(pressure);
    webkit_web_context_set_cache_model(context, WEBKIT_CACHE_MODEL_DOCUMENT_VIEWER);
    WebKitNetworkSession *session = webkit_network_session_new_ephemeral();
    manager = webkit_network_session_get_cookie_manager(session);
    webkit_cookie_manager_set_accept_policy(manager, WEBKIT_COOKIE_POLICY_ACCEPT_NO_THIRD_PARTY);
    WebKitSettings *settings = webkit_settings_new();
    webkit_settings_set_enable_page_cache(settings, FALSE);
    webkit_settings_set_enable_media(settings, FALSE);
    webkit_settings_set_enable_webrtc(settings, FALSE);
    webkit_settings_set_enable_webgl(settings, FALSE);
    webkit_settings_set_enable_smooth_scrolling(settings, FALSE);
    if (compact) webkit_settings_set_enable_2d_canvas_acceleration(settings, FALSE);
    webkit_settings_set_enable_write_console_messages_to_stdout(settings, FALSE);
    web = g_object_new(WEBKIT_TYPE_WEB_VIEW, "display", display, "network-session", session,
                       "web-context", context, "settings", settings, NULL);
    // Pale placeholders and gradient link text can disappear in grayscale.
    // Preserve page geometry, control states, and the website's own events.
    WebKitUserStyleSheet *contrast = webkit_user_style_sheet_new(
        "input::placeholder,textarea::placeholder{opacity:1!important;color:#646464!important;"
        "-webkit-text-fill-color:#646464!important;background-color:white!important}"
        "a[href]:not(:empty):not(:has(img,svg)){color:#111!important;"
        "-webkit-text-fill-color:#111!important;background:#fff!important;"
        "text-decoration:underline!important}",
        WEBKIT_USER_CONTENT_INJECT_TOP_FRAME, WEBKIT_USER_STYLE_LEVEL_USER, NULL, NULL);
    webkit_user_content_manager_add_style_sheet(webkit_web_view_get_user_content_manager(web), contrast);
    webkit_user_style_sheet_unref(contrast);
    view = webkit_web_view_get_wpe_view(web);
    if (!view) return 1;
    g_signal_connect(view, "buffer-rendered", G_CALLBACK(rendered), NULL);
    WPEToplevel *window = wpe_display_create_toplevel(display, 1);
    wpe_view_set_toplevel(view, window);
    wpe_toplevel_resize(window, surface_width, surface_height);
    wpe_view_resized(view, surface_width, surface_height);
    if (compact) webkit_web_view_set_zoom_level(web, (double)surface_width / WIDTH);
    wpe_view_set_visible(view, TRUE);
    wpe_view_map(view);
    wpe_view_focus_in(view);
    g_signal_connect(web, "decide-policy", G_CALLBACK(policy), NULL);
    g_signal_connect(web, "permission-request", G_CALLBACK(deny), NULL);
    g_signal_connect(web, "run-file-chooser", G_CALLBACK(deny_files), NULL);
    g_signal_connect(web, "load-changed", G_CALLBACK(load), NULL);
    g_signal_connect(web, "load-failed", G_CALLBACK(failure), NULL);
    g_signal_connect(web, "web-process-terminated", G_CALLBACK(terminated), NULL);
    pending = TRUE;
    webkit_web_view_load_uri(web, target);
    g_main_loop_run(g_main_loop_new(NULL, FALSE));
    return 1;
}
