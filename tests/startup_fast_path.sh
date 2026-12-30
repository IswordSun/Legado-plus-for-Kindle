#!/bin/sh
# Offline checks for startup fast-path helpers without modifying the host system.
set -eu
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# Provide a real fcntl.flock shim when running on hosts without util-linux flock.
BIN="$WORK/bin"
mkdir -p "$BIN"
if ! command -v flock >/dev/null 2>&1; then
    cat > "$BIN/flock" <<'EOF'
#!/usr/bin/env python3
import fcntl, sys
mode = fcntl.LOCK_EX
fd = None
for arg in sys.argv[1:]:
    if arg == "-s":
        mode = fcntl.LOCK_SH
    elif arg == "-x":
        mode = fcntl.LOCK_EX
    elif arg == "-n":
        mode |= fcntl.LOCK_NB
    elif arg.isdigit():
        fd = int(arg)
if fd is None:
    sys.exit(2)
fcntl.flock(fd, mode)
EOF
    chmod +x "$BIN/flock"
fi
if ! stat -Lc %s "$ROOT_DIR/device/start.sh" >/dev/null 2>&1; then
    cat > "$BIN/stat" <<'EOF'
#!/usr/bin/env python3
import os, sys
fmt = None
follow = False
files = []
args = sys.argv[1:]
i = 0
while i < len(args):
    a = args[i]
    if a == "-L":
        follow = True
    elif a == "-c" and i + 1 < len(args):
        fmt = args[i + 1]
        i += 1
    elif a == "-Lc" and i + 1 < len(args):
        follow = True
        fmt = args[i + 1]
        i += 1
    else:
        files.append(a)
    i += 1
for p in files:
    st = os.stat(p) if follow else os.lstat(p)
    if fmt == "%s":
        print(st.st_size)
    elif fmt == "%u":
        print(st.st_uid)
    elif fmt == "%i:%s:%Y":
        print(f"{st.st_ino}:{st.st_size}:{int(st.st_mtime)}")
    elif fmt == "%s:%Y":
        print(f"{st.st_size}:{int(st.st_mtime)}")
    else:
        sys.exit(2)
EOF
    chmod +x "$BIN/stat"
fi
export PATH="$BIN:$PATH"

# 1. kindle-pages lazy wrapper: silent stdout, first-call stage, second-call reuse.
RT="$WORK/runtime"
SRC_ROOT="$WORK/usb"
target=kindlehf
mkdir -p "$RT/bin/$target" "$SRC_ROOT/bin/$target"
cat > "$SRC_ROOT/bin/$target/kindle-pages" <<'EOF'
#!/bin/sh
printf 'PAGE:%s\n' "$*"
EOF
chmod +x "$SRC_ROOT/bin/$target/kindle-pages"

RUNTIME="$RT"
ROOT="$SRC_ROOT"
KL_STAGED_PAGE_DECODER="$WORK/private/runtime-kindle-pages"
KL_RUNTIME_OVERFLOW="$WORK/overflow"
mkdir -p "$WORK/private"
awk '
    /^write_pages_wrapper\(\) \{/ { keep=1 }
    keep { print }
    keep && /^EOF$/ { saw_eof=1; next }
    saw_eof && /^\}$/ { keep=0; saw_eof=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/pages_fn.sh"
. "$WORK/pages_fn.sh"
write_pages_wrapper "$RT/bin/$target"
[ -x "$RT/bin/$target/kindle-pages" ]
out1=$("$RT/bin/$target/kindle-pages" render doc.pdf)
[ "$out1" = "PAGE:render doc.pdf" ]
[ -x "$RT/bin/$target/.kindle-pages.bin" ]
# Remove source to verify second invocation reuses the staged binary.
rm -f "$SRC_ROOT/bin/$target/kindle-pages"
out2=$("$RT/bin/$target/kindle-pages" info doc.pdf)
[ "$out2" = "PAGE:info doc.pdf" ]
echo "LAZY_PAGES_WRAPPER_OK"

# 2. kindle-worker background staging + open-reader.sh lock/availability gate.
cat > "$SRC_ROOT/bin/$target/kindle-worker" <<'EOF'
#!/bin/sh
printf 'WORKER:%s\n' "$*"
EOF
chmod +x "$SRC_ROOT/bin/$target/kindle-worker"
cat > "$SRC_ROOT/bin/$target/kindle-mobi" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$SRC_ROOT/bin/$target/kindle-mobi"
bin="$RT/bin/$target"
KL_STAGED_BINARIES="$WORK/private/runtime-bin"
awk '
    /^stage_worker_background\(\) \{/ || /^start_worker_staging\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/worker_fn.sh"
. "$WORK/worker_fn.sh"
start_worker_staging ""
[ -n "${KL_WORKER_STAGE_LOCK:-}" ]
[ -f "$KL_WORKER_STAGE_LOCK" ]
cat > "$WORK/fake-reader" <<'EOF'
#!/bin/sh
test -x "$3"
printf 'READER:%s:%s\n' "$1" "$3"
EOF
chmod +x "$WORK/fake-reader"
reader_out=$(
    KL_CORE_SESSION_STATE="$WORK/state" \
    KL_BOOK="$WORK/absent-book" \
    KL_CHAPTER="$WORK/absent-chapter" \
    KL_READER="$WORK/fake-reader" \
    KL_FONT="$WORK/font.ttf" \
    KL_WORKER="$bin/kindle-worker" \
    KL_WORKER_STATE="$WORK/wstate" \
    KL_POSITION="$WORK/pos" \
    KL_INBOX="$WORK/inbox" \
    KL_PROGRESS="$WORK/progress" \
    sh "$ROOT_DIR/device/open-reader.sh"
)
[ "$reader_out" = "READER:--library:$bin/kindle-worker" ]
[ -x "$bin/kindle-worker" ]
[ -f "$RT/.worker-stage.rc" ]
[ "$(cat "$RT/.worker-stage.rc")" = 0 ]
[ ! -e "$RT/.worker-stage.pid" ]
# A late failure (e.g. a missing decoder link) can leave an executable behind.
for status in 1 missing; do
    if [ "$status" = missing ]; then rm -f "$RT/.worker-stage.rc"; else echo 1 > "$RT/.worker-stage.rc"; fi
    if KL_CORE_SESSION_STATE="$WORK/state" KL_BOOK="$WORK/absent-book" KL_CHAPTER="$WORK/absent-chapter" \
        KL_READER="$WORK/fake-reader" KL_WORKER="$bin/kindle-worker" KL_FONT=font KL_WORKER_STATE=state \
        KL_INBOX=inbox KL_PROGRESS=progress sh "$ROOT_DIR/device/open-reader.sh" 2>"$WORK/failed"; then
        echo 'reader accepted an incomplete worker' >&2
        exit 1
    fi
    grep -q 'staging incomplete' "$WORK/failed"
done
echo "ASYNC_WORKER_STAGING_OK"

# 3. portable-power-session.sh never uses contract cache when FS override is set.
FS="$WORK/mock-fs"
mkdir -p "$FS/usr/bin" "$FS/usr/lib" "$FS/etc/kdb.src/wario/system/daemon/powerd"
echo bad > "$FS/usr/bin/powerd"
echo bad > "$FS/usr/lib/libpowerutil.so.1.0"
for k in KAF_NAME BLANKET_NAME USB_CONFIGURED_EVENT USB_UNCONFIGURED_EVENT; do
    touch "$FS/etc/kdb.src/wario/system/daemon/powerd/$k"
done
mkdir -p "$WORK/mock-tool/bin/kindlehf" "$WORK/mock-tool/bin"
cp "$ROOT_DIR/device/session/platform.sh" "$WORK/mock-tool/bin/"
cat > "$WORK/mock-tool/bin/kindlehf/device-info" <<'EOF'
#!/bin/sh
echo Basic2024
EOF
chmod +x "$WORK/mock-tool/bin/kindlehf/device-info"
cat > "$WORK/mock-tool/bin/kindlehf/framework-session" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$WORK/mock-tool/bin/kindlehf/framework-session"
if RUNTIME="$WORK/mock-tool" KL_CORE_RELEASE_TEST_FS="$FS" KL_CORE_DEVICE_MODEL=Basic2024 \
    sh "$ROOT_DIR/device/session/portable-power-session.sh" --check >"$WORK/pps.out" 2>"$WORK/pps.err"; then
    echo "expected mocked firmware rejection" >&2
    exit 1
fi
grep -q 'native_sleep_rejected=firmware' "$WORK/pps.err"
echo "POWER_CACHE_MOCK_BYPASS_OK"

# 4. reload_powerd polls with usleep and verifies frontlight preservation.
awk '
    /^power_query\(\) \{/ || /^daemon_name_ok\(\) \{/ || /^reload_powerd\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/session/power-session.sh" > "$WORK/power_fn.sh"
. "$WORK/power_fn.sh"
PROC="$WORK/proc"
mkdir -p "$PROC/4242"
echo powerd > "$PROC/4242/comm"
echo "4242 (powerd) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 1 0 12345 0 0" > "$PROC/4242/stat"
GET="$BIN/mock-get"
SET="$BIN/mock-set"
INITCTL="$BIN/mock-initctl"
SIGNAL="$BIN/mock-kill"
cat > "$GET" <<'EOF'
#!/bin/sh
echo 10
EOF
cat > "$SET" <<'EOF'
#!/bin/sh
n=$(cat "$WORK_SET_COUNT" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$WORK_SET_COUNT"
[ "$n" -ge 3 ]
EOF
cat > "$INITCTL" <<'EOF'
#!/bin/sh
echo "powerd start/running, process 4242"
EOF
cat > "$SIGNAL" <<'EOF'
#!/bin/sh
[ "$1" = -HUP ] && [ "$2" = 4242 ]
EOF
chmod +x "$GET" "$SET" "$INITCTL" "$SIGNAL"
WORK_SET_COUNT="$WORK/set-count"
export WORK_SET_COUNT
usleep() { :; }
reload_powerd
[ "$(cat "$WORK_SET_COUNT")" -eq 3 ]
echo "RELOAD_POWERD_FAST_POLL_OK"

# 5. runtime_cleanup extracted from start.sh parses cleanly as POSIX sh.
awk '
    /^runtime_cleanup='\''/ { keep=1 }
    keep { print }
    keep && /^'\''$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/rc_assign.sh"
[ -s "$WORK/rc_assign.sh" ]
. "$WORK/rc_assign.sh"
[ -n "${runtime_cleanup:-}" ]
printf '%s\n' "$runtime_cleanup" | sh -n
echo "RUNTIME_CLEANUP_SYNTAX_OK"
(
    export KL_CORE_RUN_ROOT="$WORK/runs" KL_CORE_GUARD_DIR="$WORK/guard" KL_RUNTIME_TMP="$WORK/runtime-tmp"
    export ROOT RUNTIME KL_STAGED_BINARIES KL_RUNTIME_OVERFLOW KL_STAGED_PAGE_DECODER
    rm -f "$bin/kindle-worker"
    stage_worker_background() {
        sleep 0.2
        [ -d "$RUNTIME" ] && touch "$WORK/copied"
    }
    start_worker_staging ""
    # Never send signals using a stale PID left by another release.
    echo 99999 > "$RT/.worker-stage.pid"
    kill() { touch "$WORK/signalled"; return 1; }
    ( eval "$runtime_cleanup" )
    wait
    [ -e "$WORK/copied" ] && [ ! -e "$WORK/signalled" ] && [ ! -e "$RUNTIME" ]
)
echo "WORKER_CLEANUP_WAIT_OK"

# 6. portable_entry_restore avoids redundant startdefault when Home/KPPMainApp
# is already restored, and still calls startdefault for live-restart or non-Home.
awk '
    /^portable_entry_restore\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/session/kindle-session.sh" > "$WORK/per_fn.sh"
. "$WORK/per_fn.sh"
LIPC_GET="$BIN/mock-kpp-get"
LIPC_SET="$BIN/mock-kpp-set"
SLEEP_MARK="$WORK/per-slept"
SET_MARK="$WORK/per-set"
MARK_LOG="$WORK/per-marks"
cat > "$LIPC_GET" <<'EOF'
#!/bin/sh
cat "$MOCK_ACTIVE_APP"
EOF
cat > "$LIPC_SET" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SET_MARK"
exit 0
EOF
chmod +x "$LIPC_GET" "$LIPC_SET"
export SET_MARK MOCK_ACTIVE_APP
mark() { printf '%s\n' "$1" >> "$MARK_LOG"; }
sleep() { echo slept > "$SLEEP_MARK"; }

# 6a. restore.screen.done (no launch.screen/warm.screen.partial/restore.screen.live)
# + KPPMainApp -> portable_home_retained, no startdefault, no sleep.
ENTRY_STATE="$WORK/entry-state-a"
mkdir -p "$ENTRY_STATE"
echo verified > "$ENTRY_STATE/warm.entry"
touch "$ENTRY_STATE/restore.screen.done"
echo com.lab126.KPPMainApp > "$WORK/active-app-a"
STATE="$ENTRY_STATE"; RETURN_APP=com.lab126.booklet.home; MOCK_ACTIVE_APP="$WORK/active-app-a"
rm -f "$SLEEP_MARK" "$SET_MARK" "$MARK_LOG"
portable_entry_restore 8>/dev/null
grep -qx 'portable_home_retained' "$MARK_LOG"
[ ! -e "$SET_MARK" ]
[ ! -e "$SLEEP_MARK" ]
[ ! -e "$ENTRY_STATE/restore.entry.degraded" ]

# 6b. restore.screen.done + restore.screen.live + KPPMainApp -> calls startdefault,
# exits loop on first check with 0 sleeps and no restore.entry.degraded.
ENTRY_STATE="$WORK/entry-state-b"
mkdir -p "$ENTRY_STATE"
echo verified > "$ENTRY_STATE/warm.entry"
touch "$ENTRY_STATE/restore.screen.done" "$ENTRY_STATE/restore.screen.live"
echo com.lab126.KPPMainApp > "$WORK/active-app-b"
STATE="$ENTRY_STATE"; RETURN_APP=com.lab126.booklet.home; MOCK_ACTIVE_APP="$WORK/active-app-b"
rm -f "$SLEEP_MARK" "$SET_MARK" "$MARK_LOG"
portable_entry_restore 8>/dev/null
grep -qx 'com.lab126.appmgrd startdefault 1' "$SET_MARK"
[ ! -e "$SLEEP_MARK" ]
[ ! -e "$ENTRY_STATE/restore.entry.degraded" ]

# 6c. restore.screen.done (no restore.screen.live) + mesquite (KUAL) -> calls startdefault.
ENTRY_STATE="$WORK/entry-state-c"
mkdir -p "$ENTRY_STATE"
echo verified > "$ENTRY_STATE/warm.entry"
touch "$ENTRY_STATE/restore.screen.done"
echo com.lab126.mesquite > "$WORK/active-app-c"
STATE="$ENTRY_STATE"; RETURN_APP=com.lab126.booklet.home; MOCK_ACTIVE_APP="$WORK/active-app-c"
rm -f "$SLEEP_MARK" "$SET_MARK" "$MARK_LOG"
portable_entry_restore 8>/dev/null
grep -qx 'com.lab126.appmgrd startdefault 1' "$SET_MARK"
echo "PORTABLE_ENTRY_KPP_OK"

# 7. preflight.sh skips device-info --check when KL_PREFLIGHT_PROFILE_VERIFIED=1.
PF_ROOT="$WORK/pf-root"
PF_BIN="$WORK/pf-bin"
mkdir -p "$PF_ROOT/bin/kindlehf" "$PF_BIN"
sed 's|^PATH=/usr/sbin:/usr/bin:/sbin:/bin$|# test preserves caller PATH|' "$ROOT_DIR/device/preflight.sh" > "$PF_ROOT/preflight.sh"
cat > "$PF_ROOT/bin/platform.sh" <<'EOF'
select_platform() { echo kindlehf; }
check_gui_setup() { return 0; }
EOF
cat > "$PF_ROOT/bin/usb-state.sh" <<'EOF'
#!/bin/sh
echo 0
EOF
cat > "$PF_ROOT/bin/kindlehf/device-info" <<'EOF'
#!/bin/sh
echo "SHOULD_NOT_RUN" >&2
exit 99
EOF
cat > "$PF_BIN/lipc-get-prop" <<'EOF'
#!/bin/sh
echo active
EOF
cat > "$PF_BIN/initctl" <<'EOF'
#!/bin/sh
echo "lab126_gui start/running, process 123"
EOF
cat > "$PF_BIN/pidof" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$PF_ROOT/bin/usb-state.sh" "$PF_ROOT/bin/kindlehf/device-info" \
    "$PF_BIN/lipc-get-prop" "$PF_BIN/initctl" "$PF_BIN/pidof"
pf_out=$(
    PATH="$PF_BIN:$PATH" \
    KL_PREFLIGHT_PROFILE_VERIFIED=1 \
    KL_CORE_DEVICE_MODEL=Basic2024 \
    KL_CORE_EINK_DRIVER=mxc \
    sh "$PF_ROOT/preflight.sh"
)
printf '%s\n' "$pf_out" | grep -q 'hardware_preflight=pass (reused)'
printf '%s\n' "$pf_out" | grep -q 'model=Basic2024'
printf '%s\n' "$pf_out" | grep -q 'target=kindlehf'
echo "PREFLIGHT_REUSE_OK"

# 6. load_launch_profile caches per-boot and invalidates when device-info changes.
awk '
    /^load_launch_profile\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/profile_fn.sh"
ROOT="$WORK/profile-usb"
RUNTIME="$WORK/profile-runtime"
target=kindlehf
bin="$RUNTIME/bin/$target"
mkdir -p "$ROOT/bin/$target" "$bin"
KL_LAUNCH_PROFILE_CACHE="$WORK/launch-profile.cache"
export KL_LAUNCH_PROFILE_CACHE
DEV_CALLS="$WORK/dev-calls"
: > "$DEV_CALLS"
export DEV_CALLS
cat > "$ROOT/bin/$target/device-info" <<'EOF'
#!/bin/sh
exit 0
EOF
cat > "$bin/device-info" <<'EOF'
#!/bin/sh
echo call >> "$DEV_CALLS"
echo "Basic2024 mtk 0 0 1"
EOF
chmod +x "$ROOT/bin/$target/device-info" "$bin/device-info"
if [ ! -r /proc/sys/kernel/random/boot_id ]; then
    sed 's|/proc/sys/kernel/random/boot_id|'"$WORK"'/boot_id|g; s|stat -c %u "$cache"|echo 0|g' \
        "$WORK/profile_fn.sh" > "$WORK/profile_fn_host.sh"
    echo "boot-aaa-111" > "$WORK/boot_id"
    . "$WORK/profile_fn_host.sh"
else
    sed 's|stat -c %u "$cache"|echo 0|g' "$WORK/profile_fn.sh" > "$WORK/profile_fn_host.sh"
    . "$WORK/profile_fn_host.sh"
fi
load_launch_profile
[ "$profile" = "Basic2024 mtk 0 0 1" ]
[ "$(wc -l < "$DEV_CALLS")" -eq 1 ]
profile=
load_launch_profile
[ "$profile" = "Basic2024 mtk 0 0 1" ]
[ "$(wc -l < "$DEV_CALLS")" -eq 1 ]
sleep 1
echo "# changed" >> "$ROOT/bin/$target/device-info"
profile=
load_launch_profile
[ "$profile" = "Basic2024 mtk 0 0 1" ]
[ "$(wc -l < "$DEV_CALLS")" -eq 2 ]
echo "PROFILE_CACHE_OK"
