#!/bin/sh
# Offline checks for light isolation mode and per-boot launch-profile cache.
set -eu
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

BIN="$WORK/bin"
mkdir -p "$BIN"

# Provide flock and GNU-compatible stat shims when running on macOS.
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
        print(0 if os.environ.get("MOCK_ROOT_UID") == "1" else st.st_uid)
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

# 1. load_launch_profile caches per-boot and invalidates when device-info changes.
awk '
    /^load_launch_profile\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/profile_fn.sh"
. "$WORK/profile_fn.sh"

# Override uid check path cleanly when running unprivileged on host.
ROOT="$WORK/usb"
RUNTIME="$WORK/runtime"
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

# Fake boot_id only if host lacks /proc/sys/kernel/random/boot_id.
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
# Second call hits cache.
profile=
load_launch_profile
[ "$profile" = "Basic2024 mtk 0 0 1" ]
[ "$(wc -l < "$DEV_CALLS")" -eq 1 ]
# Modifying device-info invalidates cache via inode/size/mtime signature.
sleep 1
echo "# changed" >> "$ROOT/bin/$target/device-info"
profile=
load_launch_profile
[ "$profile" = "Basic2024 mtk 0 0 1" ]
[ "$(wc -l < "$DEV_CALLS")" -eq 2 ]
echo "PROFILE_CACHE_OK"

# 2. light_mode_requested respects .strict-isolation and KL_ISOLATION_MODE=strict.
awk '
    /^light_mode_requested\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/lm_fn.sh"
. "$WORK/lm_fn.sh"
PRIVATE="$WORK/private"
GUARD="$WORK/guard"
mkdir -p "$PRIVATE" "$GUARD"
cat > "$BIN/pidof" <<'EOF'
#!/bin/sh
[ "$1" = awesome ] && { echo 1234; exit 0; }
exit 1
EOF
chmod +x "$BIN/pidof"
unset KL_ISOLATION_MODE
rm -f "$ROOT/.strict-isolation"
light_mode_requested ""
KL_ISOLATION_MODE=strict
if light_mode_requested ""; then echo "expected strict env override" >&2; exit 1; fi
unset KL_ISOLATION_MODE
touch "$ROOT/.strict-isolation"
if light_mode_requested ""; then echo "expected .strict-isolation override" >&2; exit 1; fi
rm -f "$ROOT/.strict-isolation"
light_mode_requested "--smoke-test"
if light_mode_requested "--recover"; then echo "expected --recover to reject light mode" >&2; exit 1; fi
echo "LIGHT_MODE_TOGGLE_OK"

# Shared helpers for checks 3, 4, 5 using isolated mock /proc, LIPC, kill, fb, refresh.
PROC_ROOT="$WORK/proc"
BOOT_ID_FILE="$WORK/light_boot_id"
echo "light-boot-xyz" > "$BOOT_ID_FILE"
mkdir -p "$PROC_ROOT/1234"
echo awesome > "$PROC_ROOT/1234/comm"
echo "1234 (awesome) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 1 0 98765 0 0" > "$PROC_ROOT/1234/stat"

EVENTS="$WORK/events"
export EVENTS PROC_ROOT BOOT_ID_FILE
cat > "$BIN/mock-kill" <<'EOF'
#!/bin/sh
sig=$1; pid=$2
echo "kill $sig $pid" >> "$EVENTS"
if [ "$pid" = 1234 ]; then
    case "$sig" in
        -STOP) echo "1234 (awesome) T 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 1 0 98765 0 0" > "$PROC_ROOT/1234/stat" ;;
        -CONT) echo "1234 (awesome) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 1 0 98765 0 0" > "$PROC_ROOT/1234/stat" ;;
    esac
fi
exit 0
EOF
cat > "$BIN/mock-lipc-get" <<'EOF'
#!/bin/sh
case "$*" in
    "-s com.lab126.blanket load") cat "$MOCK_BLANKET" ;;
    "-s com.lab126.appmgrd activeApp"|"com.lab126.appmgrd activeApp") cat "$MOCK_ACTIVE_APP" ;;
    "-s com.lab126.powerd state"|"com.lab126.powerd state") echo active ;;
    *) exit 1 ;;
esac
EOF
cat > "$BIN/mock-lipc-set" <<'EOF'
#!/bin/sh
echo "lipc-set $*" >> "$EVENTS"
case "$*" in
    "-s com.lab126.blanket unload screensaver") echo "usb" > "$MOCK_BLANKET" ;;
    "-s com.lab126.blanket load screensaver") echo "usb screensaver" > "$MOCK_BLANKET" ;;
esac
exit 0
EOF
cat > "$BIN/mock-refresh" <<'EOF'
#!/bin/sh
echo "refresh${*:+ $*}" >> "$EVENTS"
exit 0
EOF
cat > "$BIN/mock-fw" <<'EOF'
#!/bin/sh
cmd=$1
case "$cmd" in
    owner-record) echo "recorded" > "$2"; exit 0 ;;
    owner-watch) [ ! -e "$MOCK_RUNNER_DEAD" ]; exit $? ;;
    owner-pause|owner-kill|owner-stop) echo "fw $*" >> "$EVENTS"; exit 0 ;;
    *) exit 0 ;;
esac
EOF
chmod +x "$BIN/mock-kill" "$BIN/mock-lipc-get" "$BIN/mock-lipc-set" "$BIN/mock-refresh" "$BIN/mock-fw"

# Load light helpers from kindle-session.sh
awk '
    /^mark\(\) \{/ || /^fw\(\) \{/ || /^refresh_stock\(\) \{/ || /^native_quiet\(\) \{/ ||
    /^phase\(\) \{/ || /^drop_warm_snapshot\(\) \{/ ||
    /^light_proc_stat\(\) \{/ || /^light_find_awesome\(\) \{/ ||
    /^light_screensaver_detach\(\) \{/ || /^light_screensaver_restore\(\) \{/ ||
    /^light_prepare\(\) \{/ || /^light_resume_awesome\(\) \{/ ||
    /^light_restore_body\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/session/kindle-session.sh" > "$WORK/light_fns.sh"
. "$WORK/light_fns.sh"

LIPC_GET="$BIN/mock-lipc-get"
LIPC_SET="$BIN/mock-lipc-set"
PIDOF="$BIN/pidof"
KILL_CMD="$BIN/mock-kill"
SCREEN_REFRESH="$BIN/mock-refresh"
FRAMEWORK_TOOL="$BIN/mock-fw"
KL_CORE_PRIVATE_DIR="$WORK/private"
MOCK_ROOT_UID=1
export MOCK_BLANKET MOCK_ACTIVE_APP MOCK_RUNNER_DEAD MOCK_ROOT_UID
usleep() { :; }

# 3. Happy path: light_prepare + light_restore_body with KPPMainApp (no startdefault).
STATE="$WORK/state-3"
SNAPSHOT_ROOT="$WORK/snaps-3"
FRAMEBUFFER="$WORK/fb-3"
MOCK_BLANKET="$WORK/blanket-3"
MOCK_ACTIVE_APP="$WORK/active-3"
mkdir -p "$STATE" "$SNAPSHOT_ROOT"
printf 'STOCKFRAME' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
RETURN_APP=com.lab126.booklet.home
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
# Wait briefly for async screensaver detach subshell to finish.
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
[ -f "$STATE/light.request" ]
[ -f "$STATE/light.awesome" ]
[ -f "$STATE/light-screensaver.restore" ]
grep -qx 'kill -STOP 1234' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.pillow disableEnablePillow disable' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.blanket unload screensaver' "$EVENTS"
# Simulate reader drawing onto fb0 then exiting.
printf 'READERFRAME' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit"
light_restore_body > "$WORK/r3.log"
[ "$(cat "$FRAMEBUFFER")" = "STOCKFRAME" ]
grep -qx 'refresh' "$EVENTS"
grep -qx 'kill -CONT 1234' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.pillow disableEnablePillow enable' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.blanket load screensaver' "$EVENTS"
grep -qx 'lipc-set com.lab126.powerd preventScreenSaver 0' "$EVENTS"
grep -q 'event=light_home_retained' "$WORK/r3.log"
if grep -q 'startdefault' "$EVENTS"; then
    echo "unexpected startdefault when KPPMainApp already foreground" >&2
    exit 1
fi
[ -f "$STATE/done" ]
[ ! -e "$STATE/light-screensaver.restore" ]
echo "LIGHT_HAPPY_PATH_OK"

# 4. Non-Home launch (KUAL mesquite) triggers startdefault on exit.
STATE="$WORK/state-4"
SNAPSHOT_ROOT="$WORK/snaps-4"
FRAMEBUFFER="$WORK/fb-4"
MOCK_BLANKET="$WORK/blanket-4"
MOCK_ACTIVE_APP="$WORK/active-4"
mkdir -p "$STATE" "$SNAPSHOT_ROOT"
printf 'KUALFRAME' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.mesquite" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
RETURN_APP=com.lab126.booklet.home
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
touch "$STATE/app.launch" "$STATE/app.exit"
light_restore_body > "$WORK/r4.log"
grep -qx 'lipc-set com.lab126.appmgrd startdefault 1' "$EVENTS"
grep -q 'event=light_home_requested' "$WORK/r4.log"
echo "LIGHT_NON_HOME_STARTDEFAULT_OK"

# 5. --light-watchdog crash recovery restores awesome, pillow, screensaver, clears pending.
STATE="$WORK/state-5"
SNAPSHOT_ROOT="$WORK/snaps-5"
FRAMEBUFFER="$WORK/fb-5"
MOCK_BLANKET="$WORK/blanket-5"
MOCK_ACTIVE_APP="$WORK/active-5"
MOCK_RUNNER_DEAD="$WORK/runner-dead-5"
mkdir -p "$STATE" "$SNAPSHOT_ROOT" "$GUARD" "$WORK/runs/active"
echo "$STATE" > "$WORK/runs/active/session"
echo "$STATE" > "$GUARD/pending"
printf 'STOCK5' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
printf 'DIRTY5' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit" "$MOCK_RUNNER_DEAD"
KL_CORE_RUN_ROOT="$WORK/runs" \
KL_CORE_GUARD_DIR="$GUARD" \
KL_CORE_PRIVATE_DIR="$WORK/private" \
KL_CORE_WARM_SNAPSHOT_ROOT="$SNAPSHOT_ROOT" \
KL_CORE_FRAMEBUFFER="$FRAMEBUFFER" \
KL_CORE_SCREEN_REFRESH="$SCREEN_REFRESH" \
KL_CORE_FRAMEWORK_TOOL="$FRAMEWORK_TOOL" \
KL_CORE_LIPC_GET="$LIPC_GET" \
KL_CORE_LIPC_SET="$LIPC_SET" \
KL_CORE_PROC_ROOT="$PROC_ROOT" \
KL_CORE_BOOT_ID="$BOOT_ID_FILE" \
KL_CORE_PIDOF="$PIDOF" \
KL_CORE_KILL="$KILL_CMD" \
KL_RUNTIME_CLEANUP='echo cleaned > "'"$WORK"'/wd-cleaned"' \
sh "$ROOT_DIR/device/session/kindle-session.sh" --light-watchdog "$STATE" 9999 0
[ -f "$STATE/done" ]
[ ! -e "$GUARD/pending" ]
[ -f "$WORK/wd-cleaned" ]
[ "$(cat "$FRAMEBUFFER")" = "STOCK5" ]
grep -qx 'kill -CONT 1234' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.pillow disableEnablePillow enable' "$EVENTS"
grep -qx 'lipc-set -s com.lab126.blanket load screensaver' "$EVENTS"
echo "LIGHT_WATCHDOG_RECOVERY_OK"

# 6. stage_cached_runtime caches on ext4-like dir and invalidates on source change.
awk '
    /^write_pages_wrapper\(\) \{/ { keep=1 }
    keep { print }
    keep && /^EOF$/ { saw_eof=1; next }
    saw_eof && /^\}$/ { keep=0; saw_eof=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/cache_fns.sh"
awk '
    /^stage_cached_runtime\(\) \{/ { keep=1 }
    keep { print }
    keep && /^\}$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" >> "$WORK/cache_fns.sh"
# Make df report ample free space on host and fake uid=0 for the cache dir check.
sed 's|stat -c %u "$CACHE_RT"|echo 0|g; s|df -Pk "$PRIVATE"|printf "Filesystem 1024-blocks Used Available Capacity Mounted\\nfs 1024 0 200000 0%% /var/local\\n"|g' \
    "$WORK/cache_fns.sh" > "$WORK/cache_fns_host.sh"
. "$WORK/cache_fns_host.sh"

C_ROOT="$WORK/c-usb"
C_PRIV="$WORK/c-priv"
mkdir -p "$C_ROOT/bin/kindlehf" "$C_PRIV"
ROOT="$C_ROOT"
PRIVATE="$C_PRIV"
RUNTIME=/var/run/kindle-legado-runtime
target=kindlehf
scripts='kindle-session.sh portable-session.sh power-ready.lua usb-state.sh open-reader.sh wifi-upload-firewall.sh'
power_scripts='power-session.sh power-guard.sh portable-power-session.sh platform.sh'
executables='kindle-legado device-info framework-session fb-session fsr-session screen-refresh'
printf '#!/bin/sh\nexit 0\n' > "$C_ROOT/start.sh"
printf '#!/bin/sh\nexit 0\n' > "$C_ROOT/preflight.sh"
for f in $scripts $power_scripts; do printf '#!/bin/sh\nexit 0\n' > "$C_ROOT/bin/$f"; done
for f in $executables kindle-worker kindle-mobi kindle-pages; do
    printf '#!/bin/sh\nexit 0\n' > "$C_ROOT/bin/kindlehf/$f"
    chmod +x "$C_ROOT/bin/kindlehf/$f"
done
unset KL_CORE_RELEASE_TEST_FS
KL_STAGED_PAGE_DECODER="$WORK/c-pages"
KL_RUNTIME_OVERFLOW="$WORK/c-overflow"
stage_cached_runtime
[ "$KL_RUNTIME_CACHED" = 1 ]
[ "$RUNTIME" = "$C_PRIV/cached-runtime" ]
[ -f "$C_PRIV/cached-runtime/.manifest" ]
[ -x "$C_PRIV/cached-runtime/bin/kindlehf/kindle-worker" ]
# Second call hits cache (no rewrite of marker placed inside cache dir).
touch "$C_PRIV/cached-runtime/.hit-marker"
stage_cached_runtime
[ "$KL_RUNTIME_CACHED" = 1 ]
[ -f "$C_PRIV/cached-runtime/.hit-marker" ]
# Changing a source file invalidates cache and rebuilds (marker removed).
sleep 1
echo "# updated" >> "$C_ROOT/bin/kindle-session.sh"
stage_cached_runtime
[ "$KL_RUNTIME_CACHED" = 1 ]
[ ! -e "$C_PRIV/cached-runtime/.hit-marker" ]
echo "CACHED_RUNTIME_OK"

# 7. runtime_cleanup parses cleanly, keeps cached runtime, and cleans KL_RUNTIME_TMP.
awk '
    /^runtime_cleanup='\''/ { keep=1 }
    keep { print }
    keep && /^'\''$/ { keep=0 }
' "$ROOT_DIR/device/start.sh" > "$WORK/rc2_assign.sh"
[ -s "$WORK/rc2_assign.sh" ]
. "$WORK/rc2_assign.sh"
printf '%s\n' "$runtime_cleanup" | sh -n
RC_TMP="$WORK/rc-tmp"
mkdir -p "$RC_TMP" "$C_PRIV/cached-runtime"
touch "$RC_TMP/cookie"
KL_CORE_RUN_ROOT="$WORK/rc-empty-runs" \
KL_CORE_GUARD_DIR="$WORK/rc-empty-guard" \
KL_RUNTIME_TMP="$RC_TMP" \
KL_RUNTIME_CACHED=1 \
RUNTIME="$C_PRIV/cached-runtime" \
ROOT="$C_ROOT" \
KL_STAGED_BINARIES="$WORK/rc-none" \
KL_RUNTIME_OVERFLOW="$WORK/rc-ov" \
KL_STAGED_PAGE_DECODER="$WORK/rc-pg" \
sh -c "$runtime_cleanup"
[ -d "$C_PRIV/cached-runtime" ]
[ ! -e "$RC_TMP" ]
echo "CACHED_CLEANUP_OK"

# 8. Separate LIGHT_SNAPSHOT_ROOT writes light.fbpath, restores fb0, removes snapshot, touches KL_LIGHT_ISOLATE_READY only while parent dir exists.
STATE="$WORK/state-8"
SNAPSHOT_ROOT="$WORK/snaps-8"
LIGHT_SNAPSHOT_ROOT="$WORK/shm-snaps-8"
FRAMEBUFFER="$WORK/fb-8"
MOCK_BLANKET="$WORK/blanket-8"
MOCK_ACTIVE_APP="$WORK/active-8"
READY_DIR="$WORK/isolate-dir-8"
READY_FILE="$READY_DIR/ready"
mkdir -p "$STATE" "$SNAPSHOT_ROOT" "$READY_DIR"
rm -f "$READY_FILE"
printf 'STOCK8' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
RETURN_APP=com.lab126.booklet.home
: > "$EVENTS"
KL_LIGHT_ISOLATE_READY="$READY_FILE" light_prepare 8>/dev/null 9>/dev/null
[ -f "$READY_FILE" ]
[ -f "$STATE/light.fbpath" ]
[ "$(cat "$STATE/light.fbpath")" = "$LIGHT_SNAPSHOT_ROOT/state-8.fb" ]
[ -f "$LIGHT_SNAPSHOT_ROOT/state-8.fb" ]
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
rm -rf "$READY_DIR"
printf 'DIRTY8' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit"
KL_LIGHT_ISOLATE_READY="$READY_FILE" light_restore_body > "$WORK/r8.log"
[ "$(cat "$FRAMEBUFFER")" = "STOCK8" ]
[ ! -e "$LIGHT_SNAPSHOT_ROOT/state-8.fb" ]
[ ! -e "$READY_DIR" ]
[ ! -e "$READY_FILE" ]
[ -f "$STATE/done" ]
echo "LIGHT_SHM_AND_ISOLATE_READY_OK"

# Mock fb-session binaries for tests 9-11.
cat > "$BIN/mock-fb-tool" <<'EOF'
#!/bin/sh
cmd=$1; path=$2
echo "fb-tool $cmd" >> "$EVENTS"
case "$cmd" in
    snap)
        { printf 'WRSNAP1:'; cat "$FRAMEBUFFER"; } > "$path.new" && mv "$path.new" "$path"
        ;;
    restore-frame)
        head=$(dd if="$path" bs=1 count=8 2>/dev/null)
        [ "$head" = "WRSNAP1:" ] || exit 1
        dd if="$path" bs=1 skip=8 of="$FRAMEBUFFER" 2>/dev/null
        ;;
    *)
        exit 2
        ;;
esac
EOF
cat > "$BIN/mock-fb-tool-fail" <<'EOF'
#!/bin/sh
echo "fb-tool-fail $1" >> "$EVENTS"
exit 2
EOF
chmod +x "$BIN/mock-fb-tool" "$BIN/mock-fb-tool-fail"
export FRAMEBUFFER

# 9. Happy path: light_prepare + light_restore_body use FB_TOOL snap/restore-frame.
STATE="$WORK/state-9"
SNAPSHOT_ROOT="$WORK/snaps-9"
LIGHT_SNAPSHOT_ROOT="$WORK/shm-snaps-9"
FRAMEBUFFER="$WORK/fb-9"
MOCK_BLANKET="$WORK/blanket-9"
MOCK_ACTIVE_APP="$WORK/active-9"
FB_TOOL="$BIN/mock-fb-tool"
mkdir -p "$STATE" "$SNAPSHOT_ROOT"
printf 'STOCK9' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
RETURN_APP=com.lab126.booklet.home
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
[ -f "$STATE/light.fbsnap" ]
[ "$(cat "$LIGHT_SNAPSHOT_ROOT/state-9.fb")" = "WRSNAP1:STOCK9" ]
grep -qx 'fb-tool snap' "$EVENTS"
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
printf 'DIRTY9' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit"
light_restore_body > "$WORK/r9.log"
grep -qx 'fb-tool restore-frame' "$EVENTS"
[ "$(cat "$FRAMEBUFFER")" = "STOCK9" ]
[ ! -e "$LIGHT_SNAPSHOT_ROOT/state-9.fb" ]
[ -f "$STATE/done" ]
echo "LIGHT_FBSNAP_HAPPY_PATH_OK"

# 10. Fallback: failing FB_TOOL snap clears light.fbsnap and falls back to raw copy.
STATE="$WORK/state-10"
SNAPSHOT_ROOT="$WORK/snaps-10"
LIGHT_SNAPSHOT_ROOT="$WORK/shm-snaps-10"
FRAMEBUFFER="$WORK/fb-10"
MOCK_BLANKET="$WORK/blanket-10"
MOCK_ACTIVE_APP="$WORK/active-10"
FB_TOOL="$BIN/mock-fb-tool-fail"
mkdir -p "$STATE" "$SNAPSHOT_ROOT"
printf 'STOCK10' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
RETURN_APP=com.lab126.booklet.home
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
[ ! -e "$STATE/light.fbsnap" ]
[ "$(cat "$LIGHT_SNAPSHOT_ROOT/state-10.fb")" = "STOCK10" ]
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
printf 'DIRTY10' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit"
light_restore_body > "$WORK/r10.log"
if grep -qx 'fb-tool-fail restore-frame' "$EVENTS"; then
    echo "unexpected restore-frame call after snap fallback" >&2
    exit 1
fi
[ "$(cat "$FRAMEBUFFER")" = "STOCK10" ]
[ ! -e "$LIGHT_SNAPSHOT_ROOT/state-10.fb" ]
[ -f "$STATE/done" ]
echo "LIGHT_FBSNAP_FALLBACK_OK"

# 11. Watchdog recovery uses FB_TOOL restore-frame when light.fbsnap is present.
STATE="$WORK/state-11"
SNAPSHOT_ROOT="$WORK/snaps-11"
LIGHT_SNAPSHOT_ROOT="$WORK/shm-snaps-11"
FRAMEBUFFER="$WORK/fb-11"
MOCK_BLANKET="$WORK/blanket-11"
MOCK_ACTIVE_APP="$WORK/active-11"
MOCK_RUNNER_DEAD="$WORK/runner-dead-11"
FB_TOOL="$BIN/mock-fb-tool"
mkdir -p "$STATE" "$SNAPSHOT_ROOT" "$GUARD" "$WORK/runs/active"
echo "$STATE" > "$WORK/runs/active/session"
echo "$STATE" > "$GUARD/pending"
printf 'STOCK11' > "$FRAMEBUFFER"
echo "usb screensaver" > "$MOCK_BLANKET"
echo "com.lab126.KPPMainApp" > "$MOCK_ACTIVE_APP"
echo 0 > "$STATE/screensaver.before"
: > "$EVENTS"
light_prepare 8>/dev/null 9>/dev/null
[ -f "$STATE/light.fbsnap" ]
i=0
while [ "$i" -lt 40 ] && [ ! -f "$STATE/light-screensaver.restore" ]; do
    python3 -c 'import time; time.sleep(0.02)'
    i=$((i + 1))
done
printf 'DIRTY11' > "$FRAMEBUFFER"
touch "$STATE/app.launch" "$STATE/app.exit" "$MOCK_RUNNER_DEAD"
KL_CORE_RUN_ROOT="$WORK/runs" \
KL_CORE_GUARD_DIR="$GUARD" \
KL_CORE_PRIVATE_DIR="$WORK/private" \
KL_CORE_WARM_SNAPSHOT_ROOT="$SNAPSHOT_ROOT" \
KL_CORE_LIGHT_SNAPSHOT_ROOT="$LIGHT_SNAPSHOT_ROOT" \
KL_CORE_FRAMEBUFFER="$FRAMEBUFFER" \
KL_CORE_SCREEN_REFRESH="$SCREEN_REFRESH" \
KL_CORE_FRAMEWORK_TOOL="$FRAMEWORK_TOOL" \
KL_CORE_FB_TOOL="$FB_TOOL" \
KL_CORE_LIPC_GET="$LIPC_GET" \
KL_CORE_LIPC_SET="$LIPC_SET" \
KL_CORE_PROC_ROOT="$PROC_ROOT" \
KL_CORE_BOOT_ID="$BOOT_ID_FILE" \
KL_CORE_PIDOF="$PIDOF" \
KL_CORE_KILL="$KILL_CMD" \
KL_RUNTIME_CLEANUP='echo cleaned > "'"$WORK"'/wd-cleaned-11"' \
sh "$ROOT_DIR/device/session/kindle-session.sh" --light-watchdog "$STATE" 9999 0
grep -qx 'fb-tool restore-frame' "$EVENTS"
[ "$(cat "$FRAMEBUFFER")" = "STOCK11" ]
[ ! -e "$LIGHT_SNAPSHOT_ROOT/state-11.fb" ]
[ ! -e "$GUARD/pending" ]
[ -f "$WORK/wd-cleaned-11" ]
[ -f "$STATE/done" ]
unset FB_TOOL
echo "LIGHT_FBSNAP_WATCHDOG_OK"
