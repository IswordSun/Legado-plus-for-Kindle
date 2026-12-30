#!/bin/sh
# Detached device session. All applications must run through this entry point.
# usage: setsid nohup sh kindle-session.sh /absolute/app-path [deadline-seconds]
# Explicit 0 keeps an interactive app running; omitted/default 120 bounds probes.
# Overrides below are for isolated host tests; production uses the defaults.
set -u
umask 077
INITCTL=${KL_CORE_INITCTL:-/sbin/initctl}
LIPC_GET=${KL_CORE_LIPC_GET:-lipc-get-prop}
LIPC_SET=${KL_CORE_LIPC_SET:-lipc-set-prop}
SETSID=${KL_CORE_SETSID:-setsid}
PROC_ROOT=${KL_CORE_PROC_ROOT:-/proc}
BOOT_ID_FILE=${KL_CORE_BOOT_ID:-/proc/sys/kernel/random/boot_id}
PIDOF=${KL_CORE_PIDOF:-pidof}
KILL_CMD=${KL_CORE_KILL:-kill}
APP_PATH=${1:-/mnt/us/kindle-legado/bin/kindlepw2/kindle-legado}
BIN_DIR=${APP_PATH%/*}
FSR_TOOL=${KL_CORE_FSR_TOOL-$BIN_DIR/fsr-session}
FB_TOOL=${KL_CORE_FB_TOOL:-$BIN_DIR/fb-session}
RESET_PILLOW=${KL_CORE_RESET_PILLOW:-0}
FRAMEWORK_MODE=${KL_CORE_FRAMEWORK_MODE:-stop}
FRAMEWORK_TOOL=${KL_CORE_FRAMEWORK_TOOL:-$BIN_DIR/framework-session}
POWER_TOOL=${KL_CORE_POWER_TOOL:-/mnt/us/kindle-legado/bin/power-session.sh}
POWER_ROUTE=${KL_CORE_POWER_ROUTE:-0}
PORTABLE_POWER_TOOL=${KL_CORE_PORTABLE_POWER_TOOL:-/mnt/us/kindle-legado/bin/portable-power-session.sh}
PORTABLE_TOOL=${KL_CORE_PORTABLE_TOOL:-}
USB_STATE_TOOL=${KL_CORE_USB_STATE_TOOL:-}
USB_GUARD=${KL_CORE_USB_GUARD:-0}
RETURN_APP=${KL_CORE_RETURN_APP:-com.lab126.booklet.home}
case "$RETURN_APP" in com.lab126.booklet.home|com.lab126.store) ;; *) exit 2;; esac
FRAMEBUFFER=${KL_CORE_FRAMEBUFFER:-/dev/fb0}
FBINK=${KL_CORE_FBINK:-/mnt/us/libkh/bin/fbink}
SCREEN_REFRESH=${KL_CORE_SCREEN_REFRESH:-}
LAUNCH_WINDOW_TOOL=${KL_CORE_LAUNCH_WINDOW_TOOL:-/mnt/us/kindle-legado/bin/launch-window.sh}
unset KL_CORE_ENTRY_SURFACE_READY
SNAPSHOT_ROOT=${KL_CORE_WARM_SNAPSHOT_ROOT:-/var/local/kindle-legado/stock-frames}
LIGHT_SNAPSHOT_ROOT=${KL_CORE_LIGHT_SNAPSHOT_ROOT:-$SNAPSHOT_ROOT}
RUN_ROOT=${KL_CORE_RUN_ROOT:-/var/local/kindle-legado/runs}
LOCK="$RUN_ROOT/active"
mark() {
    UPTIME=unknown
    if [ -r /proc/uptime ]; then read -r UPTIME UNUSED < /proc/uptime; fi
    echo "event=$1 epoch=$(date +%s) uptime=$UPTIME"
}

fw() { "$FRAMEWORK_TOOL" "$@" 8>&-; }
power_route() {
    if [ -f "$STATE/portable.sleep" ]; then sh "$PORTABLE_POWER_TOOL" "$@";
    else sh "$POWER_TOOL" "$@"; fi
}
# BusyBox ash can report status 2 for a failed subprocess during command
# substitution. Retry only the read-only verifier on an execution error.
# A publisher, mount or value mismatch (status 1) still fails immediately.
verify_power_route() {
    power_route verify "$STATE" 8>&- && return 0
    ROUTE_STATUS=$?
    case "$ROUTE_STATUS" in
        2|127|139)
            echo "power_route_verify_retry status=$ROUTE_STATUS"
            power_route verify "$STATE" 8>&- && return 0
            ROUTE_STATUS=$?
            ;;
    esac
    echo "watchdog restore reason=power-route status=$ROUTE_STATUS"
    return 1
}
refresh_stock() {
    if [ -f "$STATE/warm.screen.partial" ]; then "$SCREEN_REFRESH" --partial; return $?; fi
    if [ -n "$SCREEN_REFRESH" ]; then "$SCREEN_REFRESH"; else "$FBINK" -q -s -W GC16 -w; fi
}
# The kernel gate is on native storage, not the USB-exported partition. Both
# runner and watchdog retain fd 8 until USB recovery finishes; the app does not.
GUARD_DIR=${KL_CORE_GUARD_DIR:-/var/run/kindle-legado-session}
acquire_guard() {
    [ ! -L "$GUARD_DIR" ] && mkdir -p "$GUARD_DIR" && chmod 700 "$GUARD_DIR" || return 1
    [ ! -L "$GUARD_DIR/gate" ] || return 1
    exec 8>"$GUARD_DIR/gate"
    flock -n 8 || { echo 'session running or recovery in progress' >&2; return 1; }
}
check_koreader() {
    [ -z "${KL_KOREADER_CHECK:-}" ] || sh "$KL_KOREADER_CHECK" --check-koreader 8>&-
}
phase() {
    PHASE=$1; shift
    [ ! -f "$STATE/restore.$PHASE.done" ] || return 0
    if "$@" 8>&- && touch "$STATE/restore.$PHASE.done"; then return 0; fi
    echo "recovery step failed: $PHASE"
    return 1
}
native_quiet() {
    if [ -f "$STATE/app.owner" ]; then
        fw owner-stop "$STATE/app.owner"
    elif [ ! -f "$STATE/app.launch" ] || [ -f "$STATE/app.exit" ]; then
        return 0
    else
        # Publication can lag fork briefly. Never assume no owner means no app.
        return 1
    fi
}
warm_service_state() {
    if SERVICE_OUTPUT=$("$INITCTL" status "$1" 2>&1); then
        case "$SERVICE_OUTPUT" in
            "$1 start/running"|"$1 start/running, process "*) echo running;;
            "$1 stop/waiting") echo stopped;;
            *) return 1;;
        esac
    else
        SERVICE_STATUS=$?
        [ "$SERVICE_STATUS" -eq 1 ] || return 1
        case "$SERVICE_OUTPUT" in
            "Unknown job: $1"|"initctl: Unknown job: $1") echo absent;;
            *) return 1;;
        esac
    fi
}
warm_contract_prepare() {
    # Portable startup requires lab126_gui, but framework is optional. Record
    # both before pausing anything so watchdog/--recover use the same contract.
    for SERVICE in framework lab126_gui; do
        warm_service_state "$SERVICE" > "$STATE/warm.$SERVICE" || return 1
    done
    [ "$(cat "$STATE/warm.lab126_gui")" = running ] || return 1
    ENTRY_POLICY=best-effort
    # Navigation is advisory. Process ownership and stock service checks
    # above and during restore are required even if the firmware query fails.
    if ENTRY_OUTPUT=$("$LIPC_GET" com.lab126.appmgrd activeApp 2>&1); then
        case "$ENTRY_OUTPUT" in
            com.lab126.booklet.home|com.lab126.store) ENTRY_POLICY=verified;;
        esac
    else
        echo 'portable entry query unavailable; stock services verified'
    fi
    printf '%s\n' "$ENTRY_POLICY" > "$STATE/warm.entry" || return 1
    touch "$STATE/warm.portable"
}
warm_contract_verify() {
    case "$(cat "$STATE/warm.entry")" in verified|best-effort) ;; *) return 1;; esac
    for SERVICE in framework lab126_gui; do
        EXPECTED=$(cat "$STATE/warm.$SERVICE") || return 1
        case "$SERVICE:$EXPECTED" in
            framework:running|framework:stopped|framework:absent|lab126_gui:running) ;;
            *) return 1;;
        esac
        OBSERVED=$(warm_service_state "$SERVICE") || return 1
        [ "$OBSERVED" = "$EXPECTED" ] || return 1
    done
}
portable_entry_restore() {
    # UI/process, framebuffer and service restoration has already been checked.
    # appmgrd's navigation endpoint is not an isolation/liveness contract: newer
    # firmware can lose it after an initially successful activeApp query.
    case "$(cat "$STATE/warm.entry")" in verified|best-effort) ;; *) return 1;; esac
    ENTRY_TARGET=$RETURN_APP
    # Restoring the original stock frame can already expose the library.
    # On KPP firmware, sending startdefault while KPPMainApp is already
    # foreground triggers a 5s winmgr liglFlash screenPaused freeze.
    if [ "$ENTRY_TARGET" = com.lab126.booklet.home ] && [ -f "$STATE/restore.screen.done" ] &&
       [ ! -f "$STATE/restore.screen.live" ]; then
        if ENTRY_NOW=$("$LIPC_GET" com.lab126.appmgrd activeApp 2>/dev/null); then
            case "$ENTRY_NOW" in
                com.lab126.booklet.home|com.lab126.KPPMainApp)
                    mark portable_home_retained
                    return 0;;
            esac
        fi
    fi
    if [ "$ENTRY_TARGET" = com.lab126.store ]; then
        if ! "$LIPC_SET" com.lab126.appmgrd start app://com.lab126.store; then
            ENTRY_TARGET=com.lab126.booklet.home
            "$LIPC_SET" com.lab126.appmgrd startdefault 1 || true
        fi
    else
        mark portable_home_requested
        "$LIPC_SET" com.lab126.appmgrd startdefault 1 || true
    fi
    ENTRY_ATTEMPTS=0
    while [ "$ENTRY_ATTEMPTS" -lt 3 ]; do
        if ENTRY_NOW=$("$LIPC_GET" com.lab126.appmgrd activeApp 2>/dev/null); then
            if [ "$ENTRY_NOW" = "$ENTRY_TARGET" ] ||
               { [ "$ENTRY_TARGET" = com.lab126.booklet.home ] && [ "$ENTRY_NOW" = com.lab126.KPPMainApp ]; }; then
                return 0
            fi
            case "$ENTRY_NOW" in *[![:space:]]*) ;; *) break;; esac
        else break; fi
        ENTRY_ATTEMPTS=$((ENTRY_ATTEMPTS + 1))
        [ "$ENTRY_ATTEMPTS" -ge 3 ] || sleep 1 8>&-
    done
    # Never repeatedly start Home or hold USB/session locks merely because a
    # restored GUI does not publish a compatible navigation property.
    if [ "$ENTRY_TARGET" = com.lab126.store ] && [ -n "${ENTRY_NOW:-}" ]; then
        "$LIPC_SET" com.lab126.appmgrd startdefault 1 || true
    fi
    echo 'portable entry confirmation unavailable; verified GUI retained'
    printf '%s\n' navigation-unconfirmed > "$STATE/restore.entry.degraded"
}
warm_prepare() {
    # Keep the stock GUI process alive and pause it. This avoids the cold
    # lab126_gui/framework teardown that some KPP/HF devices report as a reboot.
    [ -n "$SCREEN_REFRESH" ] || return 1
    warm_contract_prepare || return 1
    # Publish the recovery intent before prepare can pause even one process.
    touch "$STATE/warm.request" || return 1
    # Only portable entry may select a separately validated Java/KPP topology.
    # The ordinary Voyage prepare retains its original required process set.
    fw portable-prepare "$STATE/warm.before" 8>&- || return 1
    if [ -n "${KL_CORE_LAUNCH_TOKEN:-}" ]; then
        # The live stock entry dialog must never become the restore snapshot.
        touch "$STATE/launch.screen" || return 1
    else
        [ ! -L "$SNAPSHOT_ROOT" ] || return 1
        mkdir -p "$SNAPSHOT_ROOT" && chmod 700 "$SNAPSHOT_ROOT" || return 1
        WARM_SCREEN="$SNAPSHOT_ROOT/${STATE##*/}.fb"
        (set -C; cat "$FRAMEBUFFER" > "$WARM_SCREEN.new") && mv "$WARM_SCREEN.new" "$WARM_SCREEN" || return 1
        if [ "${KL_CORE_DEVICE_MODEL:-}" = Paperwhite3 ]; then touch "$STATE/warm.screen.partial" || return 1; fi
    fi
    fw verify "$STATE/warm.before" 8>&- || return 1
    return 0
}
light_proc_stat() {
    [ -r "$PROC_ROOT/$1/stat" ] || return 1
    awk '{
        i = 0
        for (p = length($0); p > 0; p--) if (substr($0, p, 1) == ")") { i = p; break }
        if (i == 0) exit 1
        tail = substr($0, i + 2)
        n = split(tail, a, " ")
        if (n >= 20 && a[1] != "" && a[20] ~ /^[0-9]+$/) print a[1], a[20]
        else exit 1
    }' "$PROC_ROOT/$1/stat" 2>/dev/null
}
light_find_awesome() {
    for p in $("$PIDOF" awesome 2>/dev/null || :); do
        case "$p" in ''|*[!0-9]*) continue ;; esac
        if [ -r "$PROC_ROOT/$p/comm" ] && [ "$(cat "$PROC_ROOT/$p/comm" 2>/dev/null)" = awesome ]; then
            if STAT_LINE=$(light_proc_stat "$p"); then
                printf '%s %s\n' "$p" "${STAT_LINE#* }"
                return 0
            fi
        fi
    done
    return 1
}
light_screensaver_detach() {
    exec 6>"$STATE/light-screensaver.lock"
    flock -x 6 || return 0
    [ ! -f "$STATE/recover.request" ] && [ ! -f "$STATE/done" ] || return 0
    PASSCODE="${KL_CORE_RELEASE_TEST_FS:-}/var/local/system/userpasswdenabled"
    [ ! -e "$PASSCODE" ] && [ ! -L "$PASSCODE" ] || return 0
    MODULES=$("$LIPC_GET" -s com.lab126.blanket load 2>/dev/null || :)
    case " $MODULES " in
        *[[:space:]]ad_screensaver[[:space:]]*) return 0 ;;
        *[[:space:]]screensaver[[:space:]]*) ;;
        *) return 0 ;;
    esac
    [ ! -f "$STATE/recover.request" ] && [ ! -f "$STATE/done" ] || return 0
    touch "$STATE/light-screensaver.restore" || return 0
    "$LIPC_SET" -s com.lab126.blanket unload screensaver >/dev/null 2>&1 || true
}
light_screensaver_restore() {
    exec 6>"$STATE/light-screensaver.lock"
    flock -x 6 || return 0
    [ -f "$STATE/light-screensaver.restore" ] || return 0
    MODULES=$("$LIPC_GET" -s com.lab126.blanket load 2>/dev/null || :)
    case " $MODULES " in
        *[[:space:]]screensaver[[:space:]]*) ;;
        *) "$LIPC_SET" -s com.lab126.blanket load screensaver >/dev/null 2>&1 || true ;;
    esac
    rm -f "$STATE/light-screensaver.restore"
}
light_prepare() {
    if [ -n "${LIGHT_PRE_AWESOME_INFO:-}" ]; then
        AWESOME_INFO=$LIGHT_PRE_AWESOME_INFO
    else
        AWESOME_INFO=$(light_find_awesome) || return 1
    fi
    AWESOME_PID=${AWESOME_INFO% *}
    AWESOME_START=${AWESOME_INFO#* }
    if [ -n "${LIGHT_PRE_BOOT_ID:-}" ]; then
        BOOT_ID=$LIGHT_PRE_BOOT_ID
    else
        BOOT_ID=$(cat "$BOOT_ID_FILE" 2>/dev/null || :)
    fi
    [ -n "$BOOT_ID" ] || return 1
    printf 'LIGHTWM1 %s %s %s\n' "$BOOT_ID" "$AWESOME_PID" "$AWESOME_START" > "$STATE/light.awesome" || return 1
    touch "$STATE/light.request" "$STATE/light.pillow" || return 1
    (
        exec 5>"$STATE/light-pillow.lock"
        flock -x 5 || exit 0
        [ ! -f "$STATE/recover.request" ] && [ ! -f "$STATE/done" ] || exit 0
        "$LIPC_SET" -s com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1 || true
    ) </dev/null >/dev/null 2>&1 8>&- 9>&- &
    "$KILL_CMD" -STOP "$AWESOME_PID" || return 1
    TRIES=0
    while [ "$TRIES" -lt 20 ]; do
        if STAT_LINE=$(light_proc_stat "$AWESOME_PID"); then
            case "${STAT_LINE%% *}" in T|t) break ;; esac
        else
            return 1
        fi
        TRIES=$((TRIES + 1))
        usleep 5000 8>&- 9>&- 2>/dev/null || sleep 1 8>&- 9>&-
    done
    SNAP_DIR=${LIGHT_SNAPSHOT_ROOT:-$SNAPSHOT_ROOT}
    [ ! -L "$SNAP_DIR" ] || return 1
    mkdir -p "$SNAP_DIR" && chmod 700 "$SNAP_DIR" || return 1
    WARM_SCREEN="$SNAP_DIR/${STATE##*/}.fb"
    if [ -n "${FB_TOOL:-}" ] && [ -x "$FB_TOOL" ] && touch "$STATE/light.fbsnap" && "$FB_TOOL" snap "$WARM_SCREEN"; then
        :
    else
        rm -f "$STATE/light.fbsnap" "$WARM_SCREEN" "$WARM_SCREEN.new"
        (dd if="$FRAMEBUFFER" of="$WARM_SCREEN.new" bs=262144 2>/dev/null || (set -C; cat "$FRAMEBUFFER" > "$WARM_SCREEN.new")) &&
            mv "$WARM_SCREEN.new" "$WARM_SCREEN" || return 1
    fi
    printf '%s\n' "$WARM_SCREEN" > "$STATE/light.fbpath" || return 1
    ( light_screensaver_detach ) </dev/null >/dev/null 2>&1 8>&- 9>&- &
    mark light_ui_isolated
    if [ "${KL_LIGHT_RELEASE_ON_FRAME:-0}" != 1 ] && [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] &&
       [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ]; then
        touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || true
    fi
    return 0
}
light_resume_awesome() {
    RESUMED_ORIG=0
    if [ -f "$STATE/light.awesome" ]; then
        read -r MAGIC SAVED_BOOT SAVED_PID SAVED_START < "$STATE/light.awesome" || MAGIC=''
        CUR_BOOT=$(cat "$BOOT_ID_FILE" 2>/dev/null || :)
        if [ "$MAGIC" = LIGHTWM1 ] && [ -n "$CUR_BOOT" ] && [ "$SAVED_BOOT" = "$CUR_BOOT" ]; then
            if [ -r "$PROC_ROOT/$SAVED_PID/comm" ] && [ "$(cat "$PROC_ROOT/$SAVED_PID/comm" 2>/dev/null)" = awesome ]; then
                if STAT_LINE=$(light_proc_stat "$SAVED_PID") && [ "${STAT_LINE#* }" = "$SAVED_START" ]; then
                    "$KILL_CMD" -CONT "$SAVED_PID" 2>/dev/null || true
                    TRIES=0
                    while [ "$TRIES" -lt 20 ]; do
                        if STAT_LINE=$(light_proc_stat "$SAVED_PID"); then
                            case "${STAT_LINE%% *}" in T|t) ;; *) RESUMED_ORIG=1; break ;; esac
                        else
                            break
                        fi
                        TRIES=$((TRIES + 1))
                        usleep 10000 8>&- 9>&- 2>/dev/null || sleep 1 8>&- 9>&-
                    done
                fi
            fi
        fi
    fi
    for p in $("$PIDOF" awesome 2>/dev/null || :); do
        case "$p" in ''|*[!0-9]*) continue ;; esac
        if STAT_LINE=$(light_proc_stat "$p"); then
            case "${STAT_LINE%% *}" in T|t) "$KILL_CMD" -CONT "$p" 2>/dev/null || true ;; esac
        fi
    done
    if [ "$RESUMED_ORIG" = 0 ] && [ -f "$STATE/app.launch" ]; then
        touch "$STATE/restore.screen.live" || true
    fi
}
light_restore_body() {
    ERRORS=0
    native_quiet || { echo 'native ownership not released; awesome remains paused'; return 1; }
    mark native_quiet
    if [ -f "$STATE/power.managed" ]; then
        POWER_STATE=$("$LIPC_GET" -s com.lab126.powerd state 2>/dev/null) || POWER_STATE=unknown
        if [ "$POWER_STATE" != active ]; then
            if ! "$LIPC_SET" -i com.lab126.powerd wakeUp 1 &&
               [ "$("$LIPC_GET" -s com.lab126.powerd state 2>/dev/null)" != active ]; then ERRORS=1; fi
            mark native_sleep_wakeup
        fi
    fi
    if [ -f "$STATE/fsr.before" ]; then phase fsr "$FSR_TOOL" restore "$STATE/fsr.before" || ERRORS=1; fi
    if [ -f "$STATE/fb.before" ]; then phase fb "$FB_TOOL" restore "$STATE/fb.before" || return 1; fi
    WARM_SCREEN="$SNAPSHOT_ROOT/${STATE##*/}.fb"
    if [ -f "$STATE/light.fbpath" ] && [ ! -L "$STATE/light.fbpath" ]; then
        SAVED_FB=$(cat "$STATE/light.fbpath" 2>/dev/null || :)
        case "$SAVED_FB" in
            "$SNAPSHOT_ROOT/${STATE##*/}.fb"|"${LIGHT_SNAPSHOT_ROOT:-$SNAPSHOT_ROOT}/${STATE##*/}.fb"|"/dev/shm/kindle-legado-stock-frames/${STATE##*/}.fb")
                WARM_SCREEN=$SAVED_FB
                ;;
        esac
    fi
    if [ ! -f "$STATE/restore.screen.started" ]; then
        touch "$STATE/restore.screen.started" || return 1
        if [ -f "$WARM_SCREEN" ]; then
            FRAME_RESTORED=0
            if [ -f "$STATE/light.fbsnap" ]; then
                if [ -n "${FB_TOOL:-}" ] && [ -x "$FB_TOOL" ] && "$FB_TOOL" restore-frame "$WARM_SCREEN"; then
                    FRAME_RESTORED=1
                fi
            elif dd if="$WARM_SCREEN" of="$FRAMEBUFFER" bs=262144 2>/dev/null || cat "$WARM_SCREEN" > "$FRAMEBUFFER"; then
                FRAME_RESTORED=1
            fi
            if [ "$FRAME_RESTORED" = 1 ]; then
                if refresh_stock && touch "$STATE/restore.screen.done"; then
                    mark stock_frame_restored
                else
                    mark stock_frame_restore_failed
                    ERRORS=1
                fi
            else
                touch "$STATE/restore.screen.unrecoverable"
                ERRORS=1
            fi
        elif [ ! -f "$STATE/app.launch" ]; then
            touch "$STATE/restore.screen.done" || ERRORS=1
        fi
    fi
    if [ ! -f "$STATE/restore.ui.done" ]; then
        light_resume_awesome
        touch "$STATE/restore.ui.done" || ERRORS=1
        mark light_ui_resumed
    fi
    P_PID=
    S_PID=
    if [ -f "$STATE/light.pillow" ]; then
        (
            exec 5>"$STATE/light-pillow.lock"
            flock -x 5 || exit 0
            "$LIPC_SET" -s com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1 || true
        ) 8>&- 9>&- &
        P_PID=$!
    fi
    ( light_screensaver_restore ) 8>&- 9>&- &
    S_PID=$!
    if [ -f "$STATE/screensaver.before" ]; then
        PREVIOUS=$(cat "$STATE/screensaver.before")
        case "$PREVIOUS" in
            0|1) "$LIPC_SET" com.lab126.powerd preventScreenSaver "$PREVIOUS" >/dev/null 2>&1 || ERRORS=1 ;;
            *) ERRORS=1 ;;
        esac
    fi
    if [ ! -f "$STATE/restore.entry.done" ]; then
        ENTRY_TARGET=$RETURN_APP
        if [ "$ENTRY_TARGET" = com.lab126.booklet.home ] && [ -f "$STATE/restore.screen.done" ] &&
           [ ! -f "$STATE/restore.screen.live" ]; then
            ENTRY_NOW=$("$LIPC_GET" -s com.lab126.appmgrd activeApp 2>/dev/null || :)
            case "$ENTRY_NOW" in
                com.lab126.booklet.home|com.lab126.KPPMainApp)
                    mark light_home_retained
                    ;;
                *)
                    mark light_home_requested
                    "$LIPC_SET" com.lab126.appmgrd startdefault 1 >/dev/null 2>&1 || true
                    ;;
            esac
        elif [ "$ENTRY_TARGET" = com.lab126.store ]; then
            "$LIPC_SET" com.lab126.appmgrd start app://com.lab126.store >/dev/null 2>&1 || true
        else
            mark light_home_requested
            "$LIPC_SET" com.lab126.appmgrd startdefault 1 >/dev/null 2>&1 || true
        fi
        touch "$STATE/restore.entry.done" || ERRORS=1
    fi
    [ -z "$P_PID" ] || wait "$P_PID" 2>/dev/null || true
    [ -z "$S_PID" ] || wait "$S_PID" 2>/dev/null || true
    PRIVATE_DIR=${KL_CORE_PRIVATE_DIR:-/var/local/kindle-legado}
    if [ -L "$PRIVATE_DIR" ]; then ERRORS=1
    elif [ -d "$PRIVATE_DIR" ]; then
        if [ "$(stat -c %u "$PRIVATE_DIR")" != 0 ] || ! chmod 700 "$PRIVATE_DIR"; then ERRORS=1
        elif [ -f "$PRIVATE_DIR/session.json" ]; then
            if [ -L "$PRIVATE_DIR/session.json" ] || [ "$(stat -c %u "$PRIVATE_DIR/session.json")" != 0 ] ||
               ! chmod 600 "$PRIVATE_DIR/session.json"; then ERRORS=1; fi
        fi
    fi
    [ "$ERRORS" = 0 ] || return 1
    rm -f "$WARM_SCREEN" "$WARM_SCREEN.new" || true
    drop_warm_snapshot "$SNAPSHOT_ROOT/${STATE##*/}" || true
    mark restore_done
    touch "$STATE/done"
}
restore_body() {
    if [ -f "$STATE/light.request" ]; then
        light_restore_body
        return $?
    fi
    ERRORS=0
    native_quiet || { echo 'native ownership not released; stock UI remains isolated'; return 1; }
    mark native_quiet
    if [ -f "$STATE/launch.token" ]; then
        # Only this nonce's non-graphical publisher is closed. The stock page
        # dismisses itself once Pillow resumes; no global dialog reset occurs.
        sh "$LAUNCH_WINDOW_TOOL" quiet "$(cat "$STATE/launch.token")" 8>&- || echo 'entry window publisher cleanup deferred'
    fi
    if [ -f "$STATE/power.managed" ]; then
        POWER_STATE=$("$LIPC_GET" com.lab126.powerd state) || POWER_STATE=unknown
        if [ "$POWER_STATE" != active ]; then
            if ! "$LIPC_SET" -i com.lab126.powerd wakeUp 1 &&
               [ "$("$LIPC_GET" com.lab126.powerd state)" != active ]; then ERRORS=1; fi
            mark native_sleep_wakeup
        fi
    fi
    # FSR restoration is independent of display and touch release. Its failure
    # must not leave the UI paused; keep the lock for a later FSR retry instead.
    if [ -f "$STATE/fsr.before" ]; then phase fsr "$FSR_TOOL" restore "$STATE/fsr.before" || ERRORS=1; fi
    # The original backing page may still contain the launch window after a
    # short session. Retain the final visible frame before restoring offsets,
    # including when SIGKILL bypassed native close. This sends no screen update.
    if [ -f "$STATE/launch.screen" ] && [ -f "$STATE/app.launch" ] && [ ! -f "$STATE/restore.ui.done" ]; then
        if [ ! -f "$STATE/restore.entryframe.done" ]; then
            fw verify "$STATE/warm.before" && [ -n "$SCREEN_REFRESH" ] &&
                phase entryframe "$SCREEN_REFRESH" --retain-frame || return 1
        fi
    fi
    # Changing the framebuffer offset again after resuming stock would race its
    # renderer. Require the durable success marker before the first UI resume.
    if [ -f "$STATE/fb.before" ]; then
        phase fb "$FB_TOOL" restore "$STATE/fb.before" || return 1
    fi
    if [ -f "$STATE/warm.request" ]; then
        if [ ! -f "$STATE/restore.ui.done" ]; then
            if [ -f "$STATE/warm.before" ]; then
                if [ -f "$STATE/launch.screen" ]; then
                    # Keep the last native frame until stock hides its window
                    # and repaints Home. A captured entry window is transient:
                    # replaying its pixels on resume exposes "entering" again.
                    if [ ! -f "$STATE/restore.screen.done" ]; then
                        fw verify "$STATE/warm.before" && phase screen true || return 1
                        mark entry_frame_retained
                    fi
                elif [ ! -f "$STATE/restore.screen.started" ]; then
                    touch "$STATE/restore.screen.started" || return 1
                    WARM_SCREEN="$SNAPSHOT_ROOT/${STATE##*/}.fb"
                    if [ -f "$WARM_SCREEN" ] && fw verify "$STATE/warm.before"; then
                        if cat "$WARM_SCREEN" > "$FRAMEBUFFER"; then
                            if refresh_stock && touch "$STATE/restore.screen.done"; then
                                mark stock_frame_restored
                            else
                                mark stock_frame_restore_failed
                                ERRORS=1
                            fi
                        else touch "$STATE/restore.screen.unrecoverable"; ERRORS=1; fi
                    elif [ -f "$STATE/app.launch" ] && [ -f "$STATE/warm.portable" ]; then
                        # A restarted stock process invalidates old pixels. The
                        # portable restore below must verify the live GUI before
                        # recovery may refresh it; never replay this snapshot.
                        touch "$STATE/restore.screen.live" || return 1
                    elif [ -f "$STATE/app.launch" ]; then
                        touch "$STATE/restore.screen.unrecoverable"; ERRORS=1
                    else
                        # No native pixels were drawn if prepare never completed.
                        touch "$STATE/restore.screen.done" || ERRORS=1
                    fi
                fi
                if [ -f "$STATE/warm.portable" ]; then
                    phase ui fw portable-restore "$STATE/warm.before" || return 1
                else
                    phase ui fw restore "$STATE/warm.before" || return 1
                fi
            else touch "$STATE/restore.ui.done" || return 1; fi
            mark ui_resumed
        fi
        # A retry can request a physical refresh but never copy old stock pixels
        # over a now-running UI. Successful stages stay skipped.
        if [ -f "$STATE/restore.screen.unrecoverable" ]; then ERRORS=1;
        elif [ ! -f "$STATE/restore.screen.done" ]; then phase screen refresh_stock || ERRORS=1; fi
    elif [ -f "$STATE/pillow.reset" ]; then
        phase pillow "$INITCTL" restart pillow || ERRORS=1
        "$INITCTL" status pillow | grep -q 'start/running' || ERRORS=1
    fi
    if [ -f "$STATE/cold.request" ]; then phase cold sh "$PORTABLE_TOOL" restore "$STATE" || return 1; fi
    # Early portable failures leave stock UI in control. Older sleep journals
    # identify this path with portable.sleep alone.
    PORTABLE_UI_RETAINED=0
    if { [ -f "$STATE/portable.entry" ] || [ -f "$STATE/portable.sleep" ]; } &&
       [ ! -e "$STATE/warm.request" ] && [ ! -e "$STATE/cold.request" ] &&
       [ ! -e "$STATE/app.launch" ]; then
        PORTABLE_UI_RETAINED=1
    fi
    if [ "$PORTABLE_UI_RETAINED" = 0 ] && [ ! -f "$STATE/warm.request" ]; then
        if ! "$INITCTL" start framework; then
            "$INITCTL" status framework | grep -q 'start/running' ||
                { [ -f "$STATE/cold.request" ] && [ "$(cat "$STATE/cold.framework" 2>/dev/null)" != running ]; } ||
                return 1
        fi
    fi
    # A portable warm session verifies the services actually present at entry.
    # Daily Voyage and legacy journals retain their original framework check.
    if [ "$PORTABLE_UI_RETAINED" = 1 ]; then
        [ "$(warm_service_state lab126_gui)" = running ] || return 1
    elif [ -f "$STATE/warm.request" ] && [ -f "$STATE/warm.portable" ]; then
        warm_contract_verify || return 1
    elif [ -f "$STATE/warm.request" ]; then
        "$INITCTL" status framework | grep -q 'start/running' || return 1
    elif [ -f "$STATE/cold.request" ] && [ "$(cat "$STATE/cold.framework" 2>/dev/null)" != running ]; then
        :
    else
        "$INITCTL" status framework | grep -q 'start/running' || return 1
    fi
    if [ -f "$STATE/launch.token" ]; then
        sh "$LAUNCH_WINDOW_TOOL" close "$(cat "$STATE/launch.token")" 8>&- || echo 'entry window cleanup deferred'
    fi
    if [ -f "$STATE/power-route.request" ]; then phase power power_route restore "$STATE" || ERRORS=1; fi
    # A power-route retry can temporarily enable this again; always reapply the
    # original setting after that stage rather than trusting a previous marker.
    if [ -f "$STATE/screensaver.before" ]; then
        PREVIOUS=$(cat "$STATE/screensaver.before")
        case "$PREVIOUS" in
            0|1)
                if [ -f "$STATE/cold.request" ]; then
                    # Some KPP/HF firmware loses preventScreenSaver while the
                    # framework restarts. It is not a reason to retain the
                    # native lock; the GUI restore above is authoritative.
                    "$LIPC_SET" com.lab126.powerd preventScreenSaver "$PREVIOUS" || true
                else
                    "$LIPC_SET" com.lab126.powerd preventScreenSaver "$PREVIOUS" || ERRORS=1
                fi
                ;;
            *) ERRORS=1;;
        esac
    fi
    if [ ! -f "$STATE/restore.entry.done" ]; then
        if [ "$PORTABLE_UI_RETAINED" = 1 ]; then
            mark portable_stock_ui_retained
            touch "$STATE/restore.entry.done" || ERRORS=1
        elif [ -f "$STATE/cold.request" ]; then
            # KPP/lab126_gui can take time to publish activeApp, and some HF
            # firmware does not implement appmgrd startdefault. The GUI unit
            # has already been restarted above; never let this property wait
            # hold the native lock forever.
            "$LIPC_SET" com.lab126.appmgrd startdefault 1 || true
            echo "cold entry restored; activeApp=$("$LIPC_GET" com.lab126.appmgrd activeApp 2>/dev/null || true)"
            touch "$STATE/restore.entry.done" || ERRORS=1
        elif [ -f "$STATE/warm.request" ] && [ -f "$STATE/warm.portable" ]; then
            if portable_entry_restore; then touch "$STATE/restore.entry.done" || ERRORS=1; else ERRORS=1; fi
        else
            if [ "$RETURN_APP" = com.lab126.store ]; then
                "$LIPC_SET" com.lab126.appmgrd start app://com.lab126.store || true
                RETURN_ATTEMPTS=0
                while [ "$RETURN_ATTEMPTS" -lt 5 ]; do
                    [ "$("$LIPC_GET" com.lab126.appmgrd activeApp)" != com.lab126.store ] || break
                    sleep 1 8>&-; RETURN_ATTEMPTS=$((RETURN_ATTEMPTS + 1))
                done
                if [ "$RETURN_ATTEMPTS" -ge 5 ]; then RETURN_APP=com.lab126.booklet.home; fi
            fi
            HOME_ATTEMPTS=0
            while [ "$RETURN_APP" = com.lab126.booklet.home ] && [ "$HOME_ATTEMPTS" -lt 60 ]; do
                if [ "$((HOME_ATTEMPTS % 5))" -eq 0 ]; then "$LIPC_SET" com.lab126.appmgrd startdefault 1 || true; fi
                [ "$("$LIPC_GET" com.lab126.appmgrd activeApp)" != com.lab126.booklet.home ] || break
                sleep 1 8>&-; HOME_ATTEMPTS=$((HOME_ATTEMPTS + 1))
            done
            if [ "$HOME_ATTEMPTS" -ge 60 ]; then ERRORS=1; else touch "$STATE/restore.entry.done" || ERRORS=1; fi
        fi
    fi
    PRIVATE_DIR=${KL_CORE_PRIVATE_DIR:-/var/local/kindle-legado}
    if [ -L "$PRIVATE_DIR" ]; then ERRORS=1
    elif [ -d "$PRIVATE_DIR" ]; then
        if [ "$(stat -c %u "$PRIVATE_DIR")" != 0 ] || ! chmod 700 "$PRIVATE_DIR"; then ERRORS=1
        elif [ -f "$PRIVATE_DIR/session.json" ]; then
            if [ -L "$PRIVATE_DIR/session.json" ] || [ "$(stat -c %u "$PRIVATE_DIR/session.json")" != 0 ] ||
               ! chmod 600 "$PRIVATE_DIR/session.json"; then ERRORS=1; fi
        fi
    fi
    [ "$ERRORS" = 0 ] || return 1
    if [ -f "$STATE/warm.request" ]; then drop_warm_snapshot "$SNAPSHOT_ROOT/${STATE##*/}"; fi
    mark restore_done
    touch "$STATE/done"
}
drop_warm_snapshot() {
    [ ! -L "$SNAPSHOT_ROOT" ] || return 1
    rm -f "$1.fb" "$1.fb.new" "$1.fb.gz" "$1.fb.gz.new"
}
restore() {
    # fd 8 serializes all recovery; this directory only tells startup/children
    # that recovery has started. A failed attempt must not permanently own it.
    mkdir "$STATE/recovering" 2>/dev/null || [ -d "$STATE/recovering" ] || return 1
    touch "$STATE/recover.request" || return 1
    mark restore_begin
    restore_body; RECOVERY_RESULT=$?
    rmdir "$STATE/recovering" 2>/dev/null || true
    return "$RECOVERY_RESULT"
}
recover_attempts() {
    ATTEMPT=0
    while [ "$ATTEMPT" -lt 3 ]; do
        restore && return 0
        ATTEMPT=$((ATTEMPT + 1))
        [ "$ATTEMPT" -ge 3 ] || sleep 1 8>&-
    done
    echo 'recovery pending; retry is safe, lock retained'
    return 1
}
finish_usb() {
    # Keep native pending + kernel gate while exporting USB. No new runner can
    # enter the old gap between clearing active and resuming volumd.
    if [ -d "$LOCK" ]; then
        [ "$(cat "$LOCK/session" 2>/dev/null)" = "$STATE" ] || return 1
        mv "$LOCK" "$STATE/lock.finished" || return 1
    fi
    if [ -f "$STATE/usb.before" ]; then
        if ! fw usb-restore "$STATE/usb.before" >"$GUARD_DIR/usb.log" 2>&1; then
            if [ -d "$STATE/lock.finished" ] && [ ! -e "$LOCK" ]; then mv "$STATE/lock.finished" "$LOCK" 2>/dev/null || true; fi
            echo 'USB recovery pending' > "$GUARD_DIR/error"
            return 1
        fi
    fi
    # Native filesystem only after USB may have been exported.
    rm -f "$GUARD_DIR/pending" "$GUARD_DIR/error"
}
cover_closed() {
    [ -n "${KL_COVER_STATE:-}" ] && [ -r "$KL_COVER_STATE" ] &&
        IFS= read -r COVER_VALUE < "$KL_COVER_STATE" && [ "$COVER_VALUE" = 1 ]
}
cover_sleep() {
    # The reader has released the device and recovery has restored stock policy.
    [ -f "$STATE/power-button.sleep" ] || cover_closed || return 0
    [ "$(cat "$STATE/app.exit" 2>/dev/null)" = 0 ] &&
        [ "$(cat "$STATE/screensaver.before" 2>/dev/null)" = 0 ] || return 0
    [ "$("$LIPC_GET" com.lab126.powerd state)" = active ] || return 0
    if [ -f "$STATE/power-button.sleep" ]; then
        if "$LIPC_SET" -i com.lab126.powerd powerButton 1; then
            mark stock_button_sleep_requested
        else
            mark stock_button_sleep_unavailable
        fi
        return 0
    fi
    cover_closed || return 0
    if "$LIPC_SET" -i com.lab126.powerd powerButton 1; then
        mark stock_cover_sleep_requested
        if ! cover_closed; then "$LIPC_SET" -i com.lab126.powerd wakeUp 1 || true; fi
    else
        mark stock_cover_sleep_unavailable
    fi
}
state_valid() {
    case "$STATE" in "$RUN_ROOT"/*) NAME=${STATE#"$RUN_ROOT"/};; *) return 1;; esac
    case "$NAME" in ''|*/*|*[!a-zA-Z0-9_-]*) return 1;; esac
    [ -d "$STATE" ] && [ ! -L "$STATE" ]
}
recover_pending() {
    [ ! -L "$LOCK" ] && [ ! -L "$GUARD_DIR/pending" ] || return 1
    if [ -f "$GUARD_DIR/pending" ]; then STATE=$(cat "$GUARD_DIR/pending");
    elif [ -d "$LOCK" ]; then STATE=$(cat "$LOCK/session" 2>/dev/null) || { echo 'legacy lock needs inspection' >&2; return 1; };
    else return 0; fi
    state_valid || return 1
    fw owner-boot "$STATE/runner.owner"; BOOT_RESULT=$?
    if [ "$BOOT_RESULT" = 1 ]; then
        # Bind mounts/processes cannot survive a boot. Do not replay old PID,
        # display or power journals. Only remove our exact USB-ignore token.
        IGNORE=${KL_CORE_POWER_USB_IGNORE:-/tmp/ignore_usb_sysfs}
        if [ -f "$STATE/usb-ignore.request" ] && { [ -e "$IGNORE" ] || [ -L "$IGNORE" ]; }; then
            [ ! -L "$IGNORE" ] && fw --equal-bytes "$IGNORE" "$STATE/usb-ignore.token" && rm "$IGNORE" || return 1
        fi
        if [ -d "$LOCK" ]; then mv "$LOCK" "$STATE/lock.previous-boot" || return 1; fi
        drop_warm_snapshot "$SNAPSHOT_ROOT/${STATE##*/}" || true
        rm -f "$GUARD_DIR/pending" "$GUARD_DIR/error"
        echo 'previous-boot lock archived; old PIDs never signaled'
        return 0
    fi
    [ "$BOOT_RESULT" = 0 ] || return 1
    fw owner-status "$STATE/runner.owner"; OWNER_RESULT=$?
    [ "$OWNER_RESULT" = 1 ] || { echo 'owner still live or identity uncertain; recovery rejected' >&2; return 1; }
    RETURN_APP=$(cat "$STATE/return.app") || return 1
    case "$RETURN_APP" in com.lab126.booklet.home|com.lab126.store) ;; *) return 1;; esac
    (recover_attempts && finish_usb) >> "$STATE/session.log" 2>&1
}
if [ "${1:-}" = --light-watchdog ]; then
    STATE=$2; OWNER=$3; LIMIT=$4
    exec >> "$STATE/session.log" 2>&1
    fw owner-record "$STATE/watchdog.owner" || exit 1
    touch "$STATE/watchdog.ready" || exit 1
    ELAPSED=0
    while :; do
        [ ! -f "$STATE/done" ] || exit 0
        POWER_LOST=0
        if [ "${KL_USB_STORAGE:-0}" = 1 ] && [ -f "$USB_STATE_TOOL" ]; then
            if ! "$USB_STATE_TOOL" --local-storage; then
                echo 'watchdog restore reason=usb-storage-unavailable'; POWER_LOST=1
            fi
        fi
        if [ "$POWER_LOST" != 1 ]; then
            if fw owner-watch "$STATE/runner.owner" "$OWNER"; then
                if [ "$LIMIT" -gt 0 ] && [ "$ELAPSED" -ge "$LIMIT" ]; then
                    echo 'watchdog restore reason=session-deadline'; POWER_LOST=1
                fi
            else
                OWNER_STATUS=$?
                echo "watchdog restore reason=runner-owner-unavailable status=$OWNER_STATUS"; POWER_LOST=1
            fi
        fi
        if [ "$POWER_LOST" = 1 ]; then
            exec 7>"$STATE/restore.lock"
            flock -x 7
            if [ ! -f "$STATE/done" ]; then
                fw owner-pause "$STATE/runner.owner" "$OWNER" || true
                if ! recover_attempts; then fw owner-kill "$STATE/runner.owner" "$OWNER" || true; exit 1; fi
                fw owner-kill "$STATE/runner.owner" "$OWNER" || true
                finish_usb && sh -c "${KL_RUNTIME_CLEANUP:-:}"
                RC=$?
                exec 7>&-
                exit "$RC"
            fi
            exec 7>&-
            exit 0
        fi
        sleep 1 8>&-; ELAPSED=$((ELAPSED + 1))
    done
fi
if [ "${1:-}" = --watchdog ]; then
    STATE=$2; OWNER=$3; LIMIT=$4
    exec >> "$STATE/session.log" 2>&1
    fw owner-record "$STATE/watchdog.owner" || exit 1
    touch "$STATE/watchdog.ready" || exit 1
    ELAPSED=0
    while :; do
        if [ -f "$STATE/recover.request" ]; then
            echo 'watchdog restore reason=recover-request'
            recover_attempts && finish_usb || exit 1
            cover_sleep
            sh -c "${KL_RUNTIME_CLEANUP:-:}"
            exit 0
        fi
        POWER_LOST=0
        if [ -f "$STATE/cold.active" ]; then
            sh "$PORTABLE_TOOL" verify "$STATE" 8>&- || { echo 'watchdog restore reason=cold-framework'; POWER_LOST=1; }
            # A charger can set connected=1 without exporting storage. With
            # volumd independently paused, use the same local-RW/released-LUN
            # check as launch; unknown/exported storage still restores stock.
            if [ "$USB_GUARD" = 1 ]; then
                if [ "$("$USB_STATE_TOOL" --storage-safe)" != 0 ]; then
                    echo 'watchdog restore reason=usb-storage-exported-or-unknown'; POWER_LOST=1
                fi
            elif [ "$("$USB_STATE_TOOL")" != 0 ]; then
                echo 'watchdog restore reason=unprotected-usb-cable'; POWER_LOST=1
            fi
        fi
        if [ -f "$STATE/usb.active" ]; then
            if ! fw usb-verify "$STATE/usb.before"; then
                echo 'watchdog restore reason=usb-service-ownership'
                POWER_LOST=1
            elif [ "${KL_USB_STORAGE:-0}" = 1 ] && ! "$USB_STATE_TOOL" --local-storage; then
                echo 'watchdog restore reason=usb-storage-unavailable'
                POWER_LOST=1
            fi
        fi
        if [ -f "$STATE/power-route.active" ]; then verify_power_route || POWER_LOST=1; fi
        if [ "$POWER_LOST" != 1 ]; then
            if fw owner-watch "$STATE/runner.owner" "$OWNER"; then
                if [ "$LIMIT" -gt 0 ] && [ "$ELAPSED" -ge "$LIMIT" ]; then
                    echo 'watchdog restore reason=session-deadline'; POWER_LOST=1
                fi
            else
                OWNER_STATUS=$?
                echo "watchdog restore reason=runner-owner-unavailable status=$OWNER_STATUS"; POWER_LOST=1
            fi
        fi
        if [ "$POWER_LOST" = 1 ]; then
            fw owner-pause "$STATE/runner.owner" "$OWNER" || true
            if ! recover_attempts; then fw owner-kill "$STATE/runner.owner" "$OWNER" || true; exit 1; fi
            fw owner-kill "$STATE/runner.owner" "$OWNER" || true
            finish_usb && sh -c "${KL_RUNTIME_CLEANUP:-:}"
            exit $?
        fi
        sleep 1 8>&-; ELAPSED=$((ELAPSED + 1))
    done
fi
if [ "${1:-}" = --recover ]; then
    acquire_guard && check_koreader && recover_pending
    exit $?
fi

APP=${1:?application path required}
LIMIT=${2:-120}
if [ -n "${KL_CORE_LAUNCH_TOKEN:-}" ]; then
    case "$KL_CORE_LAUNCH_TOKEN" in *[!0-9a-f]*) exit 2;; esac
    [ "${#KL_CORE_LAUNCH_TOKEN}" = 32 ] || exit 2
    case "$FRAMEWORK_MODE:$POWER_ROUTE" in pause:*|portable:1) ;; *) exit 2;; esac
fi
case "$RESET_PILLOW" in 0|1) ;; *) exit 2;; esac
case "$FRAMEWORK_MODE" in
    stop) ;;
    light) [ -f "$USB_STATE_TOOL" ] && { [ -x "$SCREEN_REFRESH" ] || [ -x "$FBINK" ]; } && [ "$LIMIT" -ge 0 ] && [ "$LIMIT" -le 3600 ] || exit 2 ;;
    portable) [ -f "$PORTABLE_TOOL" ] && [ -f "$USB_STATE_TOOL" ] && [ "$LIMIT" -ge 0 ] && { [ "$LIMIT" -eq 0 ] || [ "$LIMIT" -le 90 ]; } || exit 2
    case "${KL_CORE_NATIVE_SLEEP:-1}" in
      0) ;;
      1) [ "$POWER_ROUTE" = 1 ] && [ "${KL_CORE_PORTABLE_WARM:-0}" = 1 ] && [ -f "$PORTABLE_POWER_TOOL" ] || exit 2;;
      *) exit 2;;
    esac;; pause) [ -x "$FRAMEWORK_TOOL" ] && { [ -x "$SCREEN_REFRESH" ] || [ -x "$FBINK" ]; } || exit 2;; *) exit 2;; esac
case "$POWER_ROUTE:$FRAMEWORK_MODE" in 0:*) ;; 1:pause) [ -f "$POWER_TOOL" ] || exit 2;; 1:portable) [ "${KL_CORE_NATIVE_SLEEP:-0}" = 1 ] || exit 2;; *) exit 2;; esac
case "$USB_GUARD" in 0) ;; 1) [ -x "$FRAMEWORK_TOOL" ] || exit 2;; *) exit 2;; esac
case "$APP" in /*) ;; *) echo "absolute application path required" >&2; exit 2;; esac
case "$LIMIT" in ''|*[!0-9]*) exit 2;; esac
[ "$LIMIT" -ge 0 ] && [ "$LIMIT" -le 3600 ] || exit 2
[ -x "$APP" ] || exit 2
type "$SETSID" >/dev/null 2>&1 || exit 2
[ -x "$FRAMEWORK_TOOL" ] || exit 1
# Recheck the actual contract in the detached runner before creating a gate.
# Unlimited daily sleep must not depend on an environment-only opt-in flag.
if [ "$FRAMEWORK_MODE:$POWER_ROUTE" = portable:1 ]; then
    sh "$PORTABLE_POWER_TOOL" --check || exit 1
fi
if [ "$FRAMEWORK_MODE" = light ] && [ "${KL_LIGHT_PREFLIGHT_OK:-0}" = 1 ]; then
    acquire_guard || exit 1
else
    acquire_guard && check_koreader || exit 1
fi
mkdir -p "$RUN_ROOT" || exit 1
ENTRY_RETURN=$RETURN_APP
recover_pending || exit 1
RETURN_APP=$ENTRY_RETURN
case "$FRAMEWORK_MODE" in
    pause|portable)
        # framework can be running while this one-shot task still needs KAF
        # and Blanket. Recheck after detaching, before any new native takeover.
        SETUP_STATE=$(warm_service_state framework_setup) || SETUP_STATE=unknown
        case "$SETUP_STATE" in
            stopped|absent) ;;
            *) echo "framework_setup_not_ready=$SETUP_STATE" >&2
               echo '系统正在完成启动，稍后重试。' >&2; exit 1;;
        esac
        ;;
esac
STATE="$RUN_ROOT/$(date +%Y%m%d-%H%M%S)-$$"
mkdir "$STATE" || exit 1
if [ "$FRAMEWORK_MODE" = portable ]; then touch "$STATE/portable.entry" || exit 1; fi
fw owner-record "$STATE/runner.owner" || exit 1
mkdir "$STATE/lock.ready" && printf '%s\n' "$STATE" > "$STATE/lock.ready/session" || exit 1
# Once active can survive a power cut, its pointer and the runner's boot identity must also survive.
# Finish the recovery record while the stock UI and USB services are still untouched.
# This record is on native storage. Flush its filesystem before publishing
# it, with the original fallback for firmware whose sync lacks -f.
sync -f "$STATE" 2>/dev/null || sync || exit 1
# KOReader can start while the initial journal is being synced.
# Check again while our journal is private and the framework is untouched.
if ! [ "$FRAMEWORK_MODE" = light -a "${KL_LIGHT_PREFLIGHT_OK:-0}" = 1 ]; then
    if ! check_koreader; then
        rm -rf "$STATE"
        exit 1
    fi
fi
mv "$STATE/lock.ready" "$LOCK" || exit 1
printf '%s\n' "$STATE" > "$GUARD_DIR/pending.new" && mv "$GUARD_DIR/pending.new" "$GUARD_DIR/pending" || exit 1
printf '%s\n' "$RETURN_APP" > "$STATE/return.app"
exec >> "$STATE/session.log" 2>&1
mark session_begin
if [ -n "${KL_CORE_LAUNCH_TOKEN:-}" ]; then
    printf '%s\n' "$KL_CORE_LAUNCH_TOKEN" > "$STATE/launch.token" || exit 1
fi

LIGHT_PRE_AWESOME_INFO=''
LIGHT_PRE_BOOT_ID=''
WATCHDOG=''
WD_SPAWNED=0
if [ "$FRAMEWORK_MODE" = light ]; then
    if [ "${KL_LIGHT_NICE_BOOST:-0}" = 1 ] && command -v nice >/dev/null 2>&1; then
        "$SETSID" nice -n 8 sh "$0" --light-watchdog "$STATE" "$$" "$LIMIT" </dev/null 8>&- 9>&- &
    else
        "$SETSID" sh "$0" --light-watchdog "$STATE" "$$" "$LIMIT" </dev/null 8>&- 9>&- &
    fi
    WATCHDOG=$!
    WD_SPAWNED=1
fi
# Read before setting; never guess the user's prior powerd state.
if [ "$FRAMEWORK_MODE" = light ] && [ "${KL_LIGHT_PREFLIGHT_OK:-0}" = 1 ] &&
   { [ "${KL_LIGHT_PREV_SS:-}" = 0 ] || [ "${KL_LIGHT_PREV_SS:-}" = 1 ]; }; then
    PREVIOUS=$KL_LIGHT_PREV_SS
elif ! PREVIOUS=$("$LIPC_GET" -i com.lab126.powerd preventScreenSaver 2>/dev/null || "$LIPC_GET" com.lab126.powerd preventScreenSaver); then
    [ -z "$WATCHDOG" ] || "$KILL_CMD" -TERM "$WATCHDOG" 2>/dev/null || true
    mv "$LOCK" "$STATE/lock.unused"; rm -f "$GUARD_DIR/pending"; exit 1
fi
case "$PREVIOUS" in 0|1) ;; *)
    [ -z "$WATCHDOG" ] || "$KILL_CMD" -TERM "$WATCHDOG" 2>/dev/null || true
    mv "$LOCK" "$STATE/lock.unused"; rm -f "$GUARD_DIR/pending"; exit 1
;; esac
printf '%s\n' "$PREVIOUS" > "$STATE/screensaver.before"
if [ "$FRAMEWORK_MODE" = light ]; then
    LIGHT_PRE_AWESOME_INFO=$(light_find_awesome) || LIGHT_PRE_AWESOME_INFO=''
    LIGHT_PRE_BOOT_ID=$(cat "$BOOT_ID_FILE" 2>/dev/null || :)
fi
if [ "$RESET_PILLOW" = 1 ]; then touch "$STATE/pillow.reset"; fi

# Finish starting the independent watchdog before changing stock services.
# Retry only if the starter exited unsuccessfully before recording an owner.
start_watchdog() {
    WD_FLAG=--watchdog
    WAIT_LIMIT=80
    if [ "$FRAMEWORK_MODE" = light ]; then
        WD_FLAG=--light-watchdog
        WAIT_LIMIT=800
    fi
    ATTEMPTS=0
    for START_ATTEMPT in 1 2; do
        if [ "$WD_SPAWNED" = 1 ]; then
            WD_SPAWNED=0
        elif [ "$FRAMEWORK_MODE" = light ] && [ "${KL_LIGHT_NICE_BOOST:-0}" = 1 ] && command -v nice >/dev/null 2>&1; then
            "$SETSID" nice -n 8 sh "$0" "$WD_FLAG" "$STATE" "$$" "$LIMIT" </dev/null 8>&- 9>&- &
            WATCHDOG=$!
        else
            "$SETSID" sh "$0" "$WD_FLAG" "$STATE" "$$" "$LIMIT" </dev/null 8>&- 9>&- &
            WATCHDOG=$!
        fi
        while [ ! -f "$STATE/watchdog.ready" ]; do
            if ! kill -0 "$WATCHDOG" 2>/dev/null; then
                wait "$WATCHDOG"
                WATCHDOG_STATUS=$?
                echo "watchdog startup exited attempt=$START_ATTEMPT status=$WATCHDOG_STATUS"
                if [ "$WATCHDOG_STATUS" -ne 0 ] && [ ! -e "$STATE/watchdog.owner" ] &&
                   [ ! -e "$STATE/watchdog.owner.new" ]; then
                    continue 2
                fi
                return 1
            fi
            if [ "$ATTEMPTS" -ge "$WAIT_LIMIT" ]; then
                echo 'watchdog startup timed out'
                return 1
            fi
            if [ "$FRAMEWORK_MODE" = light ] && usleep 10000 8>&- 2>/dev/null; then
                ATTEMPTS=$((ATTEMPTS + 1))
            elif usleep 100000 8>&- 2>/dev/null; then
                ATTEMPTS=$((ATTEMPTS + 1))
            else
                sleep 1 8>&-
                ATTEMPTS=$((ATTEMPTS + 10))
            fi
        done
        return 0
    done
    return 1
}
if ! start_watchdog; then
    echo "watchdog failed to start; framework untouched"
    mv "$LOCK" "$STATE/lock.unused" 2>/dev/null || true
    rm -f "$GUARD_DIR/pending"
    exit 1
fi
if [ "$FRAMEWORK_MODE" = light ]; then mark light_wd_ready; fi
cleanup() {
    trap '' HUP INT TERM
    touch "$STATE/recover.request"
    wait "$WATCHDOG" 2>/dev/null || true
    [ -f "$STATE/done" ] && [ ! -f "$GUARD_DIR/pending" ] || exit 1
}
light_cleanup() {
    trap '' HUP INT TERM
    touch "$STATE/recover.request"
    [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || true
    exec 7>"$STATE/restore.lock"
    flock -x 7
    if [ ! -f "$STATE/done" ]; then
        recover_attempts && finish_usb || { exec 7>&-; exit 1; }
        cover_sleep
    fi
    exec 7>&-
    if [ -n "${WATCHDOG:-}" ]; then
        "$KILL_CMD" -TERM "$WATCHDOG" 2>/dev/null || true
        wait "$WATCHDOG" 2>/dev/null || true
    fi
    [ -f "$STATE/done" ] && [ ! -f "$GUARD_DIR/pending" ] || exit 1
}
if [ "$FRAMEWORK_MODE" = light ]; then
    trap 'light_cleanup' EXIT
else
    trap 'cleanup' EXIT
fi
trap 'exit 130' INT
trap 'exit 143' TERM
trap '' HUP
if [ "$FRAMEWORK_MODE" != light ]; then
    "$LIPC_SET" com.lab126.powerd preventScreenSaver 1 || exit 1
fi
# USBMS must not export our executable, caches or recovery journal while we
# own input/display. Journal before STOP; watchdog also restores partial setup.
if [ "$USB_GUARD" = 1 ]; then
    "$FRAMEWORK_TOOL" usb-prepare "$STATE/usb.before" || exit 1
    touch "$STATE/usb.active" || exit 1
    mark usb_prepared
fi
# Dismiss the entry's modal before stopping the framework, while stock UI is
# still the only screen owner. The independent watchdog is already ready.
if [ "$RESET_PILLOW" = 1 ]; then
    "$INITCTL" restart pillow || exit 1
    "$INITCTL" status pillow | grep -q 'start/running' || exit 1
    sleep 2 8>&-
    echo "pillow reset before native UI"
fi
if [ "$FRAMEWORK_MODE" = light ]; then
    light_prepare || exit 1
elif [ "$FRAMEWORK_MODE" = portable ]; then
    if [ "$USB_GUARD" = 1 ]; then
        # Recheck after volumd is paused and all its threads verified. This
        # closes the export race between the launch preflight and UI takeover.
        [ "$("$USB_STATE_TOOL" --storage-safe)" = 0 ] || exit 1
    else
        [ "$("$USB_STATE_TOOL")" = 0 ] || exit 1
    fi
    if [ "$POWER_ROUTE" = 1 ]; then
        touch "$STATE/portable.sleep" || exit 1
        mark power_prepare_begin
        power_route prepare "$STATE" 8>&- || exit 1
        mark power_prepared
    fi
    WARM_READY=0
    if [ "${KL_CORE_PORTABLE_WARM:-0}" = 1 ]; then
        if warm_prepare; then
            WARM_READY=1
            echo "portable warm UI isolated; framework retained"
        else
            # A native-sleep session must never fall back to the cold path:
            # its independently verified readiness route owns the handshake.
            [ ! -f "$STATE/portable.sleep" ] || exit 1
            # A failed prepare may have paused part of the GUI. Resume it
            # before falling back to the cold lifecycle.
            if [ -f "$STATE/warm.before" ]; then
                fw restore "$STATE/warm.before" 8>&- || exit 1
                rm -f "$STATE/warm.before" "$SNAPSHOT_ROOT/${STATE##*/}.fb" "$SNAPSHOT_ROOT/${STATE##*/}.fb.new" || exit 1
            fi
            # Only a completed rollback may hand ownership to the cold path.
            rm -f "$STATE/warm.request" "$STATE/warm.portable" "$STATE/warm.framework" "$STATE/warm.lab126_gui" "$STATE/warm.entry" || exit 1
            echo "portable warm prepare unavailable; using cold lifecycle"
        fi
    fi
    if [ "$WARM_READY" = 0 ]; then
        sh "$PORTABLE_TOOL" prepare "$STATE" 8>&- || exit 1
    fi
elif [ "$FRAMEWORK_MODE" = pause ]; then
    "$INITCTL" status framework | grep -q 'start/running' || exit 1
    # powerd initialization queries live stock services. Configure/reload it
    # while stock UI is still the only owner, before pausing any UI threads.
    if [ "$POWER_ROUTE" = 1 ]; then
        mark power_prepare_begin
        sh "$POWER_TOOL" prepare "$STATE" 8>&- || exit 1
        mark power_prepared
    fi
    # Journal before pausing. Watchdog restore serializes with prepare's lock.
    touch "$STATE/warm.request" || exit 1
    fw prepare "$STATE/warm.before" || exit 1
    [ ! -L "$SNAPSHOT_ROOT" ] || exit 1
    mkdir -p "$SNAPSHOT_ROOT" && chmod 700 "$SNAPSHOT_ROOT" || exit 1
    WARM_SCREEN="$SNAPSHOT_ROOT/${STATE##*/}.fb"
    if [ -n "${KL_CORE_LAUNCH_TOKEN:-}" ]; then
        touch "$STATE/launch.screen" || exit 1
    else
        (set -C; cat "$FRAMEBUFFER" > "$WARM_SCREEN.new") && mv "$WARM_SCREEN.new" "$WARM_SCREEN" || exit 1
    fi
    fw verify "$STATE/warm.before" || exit 1
    echo "warm UI isolated; framework process retained"
else
    "$INITCTL" stop framework || exit 1
    # Fail closed: never start drawing/input while framework is still running.
    "$INITCTL" status framework | grep -q 'stop/waiting' || exit 1
fi
mark ui_isolated
if [ -n "${KL_CORE_LAUNCH_TOKEN:-}" ]; then
    sh "$LAUNCH_WINDOW_TOOL" native "$KL_CORE_LAUNCH_TOKEN" 8>&- || exit 1
    mark entry_window_native
    KL_CORE_ENTRY_SURFACE_READY=1; export KL_CORE_ENTRY_SURFACE_READY
fi
touch "$STATE/app.launch" || exit 1
mark native_dispatch
"$SETSID" sh -c '
    "$5" owner-record "$2/app.owner" || exit 1
    printf "%s\n" "$$" > "$2/app.pid"
    [ ! -d "$2/recovering" ] && [ ! -f "$2/recover.request" ] || exit 1
    if [ -x "$3" ]; then
        "$3" prepare "$2/fsr.before" || exit 1
    fi
    if [ -x "$4" ]; then
        "$4" prepare "$2/fb.before" || exit 1
    fi
    [ ! -d "$2/recovering" ] && [ ! -f "$2/recover.request" ] || exit 1
    if [ -f "$2/warm.request" ]; then "$5" verify "$2/warm.before" || exit 1; fi
    if [ -f "$2/cold.before" ]; then "$5" cold-verify "$2/cold.before" || exit 1; fi
    KL_CORE_SESSION_STATE="$2"
    export KL_CORE_SESSION_STATE
    exec "$1"
' sh "$APP" "$STATE" "$FSR_TOOL" "$FB_TOOL" "$FRAMEWORK_TOOL" > "$STATE/app.log" 2>&1 </dev/null 8>&- &
wait "$!"
RESULT=$?
mark native_reaped
printf '%s\n' "$RESULT" > "$STATE/app.exit"
exit "$RESULT"
