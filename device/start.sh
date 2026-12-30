#!/bin/sh
# Independent Kindle launcher. The bundled runner owns the recovery journal.
set -eu
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
ROOT=$(cd "$(dirname "$0")" && pwd)
PRIVATE=/var/local/kindle-legado
GUARD=/var/run/kindle-legado-session

fail() {
    [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || :
    printf 'Kindle-Legado: %s\n' "$1" >&2
    exit 1
}

koreader_active() {
    pidof reader.lua >/dev/null 2>&1 && return 0
    # KOReader runs its USB wrapper first and then relocates it to /var/tmp.
    [ -f /mnt/us/koreader/koreader.sh ] || [ -f /var/tmp/koreader.sh ] || return 1
    for pid in $(pidof sh); do
        if tr '\000' '\n' 2>/dev/null <"/proc/$pid/cmdline" | awk '
            NR == 1 { shell = ($0 == "/bin/sh" || $0 == "sh") }
            NR == 2 {
                wrapper = shell && ($0 == "/mnt/us/koreader/koreader.sh" || $0 == "/var/tmp/koreader.sh")
                exit
            }
            END { exit !wrapper }
        '; then
            return 0
        fi
    done
    return 1
}

# Apply the same exclusions to the document launcher, a forced light start and
# the preference shown in Settings. Voyage also needs its PagePress device.
light_policy_allows() {
    [ ! -e "$ROOT/.strict-isolation" ] && [ ! -L "$ROOT/.strict-isolation" ] &&
        [ ! -e /var/local/system/userpasswdenabled ] && [ ! -L /var/local/system/userpasswdenabled ]
}

light_model_supported() {
    case "$1" in
        ''|Touch2011|unknown|Unknown|KindleXMigu) return 1 ;;
        Voyage) [ -c /dev/keypad ] && [ -r /dev/keypad ] ;;
        *) return 0 ;;
    esac
}

# Probe before holding a document launcher or creating a persistent runtime.
# USB storage is normally noexec. The default path never runs this.
light_probe_model() (
    abi=kindlepw2
    if [ -e /lib/ld-linux-armhf.so.3 ]; then abi=kindlehf; fi
    probe="$ROOT/bin/$abi/device-info"
    if ! model=$("$probe" --model 2>/dev/null); then
        dir=$(mktemp -d /var/run/kindle-legado-probe.XXXXXX) || exit 1
        trap 'rm -f "$dir/probe"; rmdir "$dir"' EXIT
        cp "$probe" "$dir/probe" && chmod 700 "$dir/probe" || exit 1
        model=$("$dir/probe" --model) || exit 1
    fi
    printf '%s\n' "$model"
)

light_mode_requested() {
    case "${1:-}" in ''|--smoke-test) ;; *) return 1 ;; esac
    case "${KL_ISOLATION_MODE:-}" in
        light) ;;
        '') [ -f "$PRIVATE/experimental-fast-start" ] && [ ! -L "$PRIVATE/experimental-fast-start" ] || return 1 ;;
        *) return 1 ;;
    esac
    light_policy_allows || return 1
    [ ! -e "$GUARD/pending" ] && [ ! -L "$GUARD/pending" ] && [ ! -e "$PRIVATE/runs/active" ] || return 1
    pidof awesome >/dev/null 2>&1 || return 1
    LIGHT_MODEL=$(light_probe_model) || return 1
    light_model_supported "$LIGHT_MODEL"
}

# Light isolation leaves the stock Voyage framework in charge of power events.
# Check its availability at the point of use, after any wait for stock setup.
voyage_power_supported() {
    ( . "$RUNTIME/bin/power-guard.sh"; check_firmware ) &&
        initctl status framework | grep -q '^framework start/running'
}

light_profile_supported() {
    light_policy_allows && light_model_supported "$KL_CORE_DEVICE_MODEL" || return 1
    [ "$KL_CORE_DEVICE_MODEL" = Voyage ] || return 0
    [ "$KL_CORE_EINK_DRIVER" = classic ] && [ "$fsr" = 1 ] && [ -x "$bin/fsr-session" ]
}

light_mode_ready() {
    [ "$LIGHT_REQ" = 1 ] && [ "$recovering" = 0 ] &&
        [ "$LIGHT_MODEL" = "$KL_CORE_DEVICE_MODEL" ] && light_profile_supported || return 1
    [ "$KL_CORE_DEVICE_MODEL" != Voyage ] || voyage_power_supported
}

wait_document_launcher() {
    remaining=50
    while pidof sh_integration_launcher >/dev/null 2>&1; do
        if [ "$remaining" -le 0 ]; then
            echo "Kindle-Legado: document launcher is still active"
            return 1
        fi
        if usleep 100000 2>/dev/null; then
            remaining=$((remaining - 1))
        else
            sleep 1
            remaining=$((remaining - 10))
        fi
    done
    echo "Kindle-Legado: document launcher released the screen"
}

case "${1:-}" in
    '') limit=0 ;;
    --smoke-test) limit=45 ;;
    --recover) ;;
    --check-koreader)
        [ "$#" -eq 1 ] || fail 'too many arguments'
        if koreader_active; then fail 'another reading application is active'; fi
        exit 0
        ;;
    *) fail 'usage: start.sh [--smoke-test|--recover]' ;;
esac
[ "$#" -le 1 ] || fail 'too many arguments'
[ "$(id -u)" = 0 ] || fail 'KUAL root execution is required'
if [ -d "$PRIVATE" ] && [ ! -L "$PRIVATE" ] && [ "$(stat -c %u "$PRIVATE")" = 0 ]; then
    :
else
    [ ! -L "$PRIVATE" ] && mkdir -p "$PRIVATE" && [ "$(stat -c %u "$PRIVATE")" = 0 ] && chmod 700 "$PRIVATE" ||
        fail 'cannot prepare private state'
fi

type setsid >/dev/null 2>&1 && type flock >/dev/null 2>&1 ||
    fail 'missing session tools'

[ ! -L "$PRIVATE/runtime.lock" ] || fail 'invalid runtime lock'
# Reserve the session before waiting for Scriptlets. The callback inherits the
# same descriptor, which the runner and its watchdog keep until restoration.
if [ "${KL_DOCUMENT_LAUNCH:-}" = resume ]; then
    [ "$PRIVATE/runtime.lock" -ef "/proc/$$/fd/9" ] || fail 'missing inherited runtime lock'
else
    exec 9>"$PRIVATE/runtime.lock"
fi
flock -n 9 || fail 'another Kindle-Legado session is active'

if [ "${KL_DOCUMENT_LAUNCH:-}" = 1 ]; then
    # Light isolation can isolate awesome immediately without waiting for
    # Scriptlets to tear down and return to Home. Strict mode waits first.
    if light_mode_requested "${1:-}"; then
        isolate_dir=
        isolate_ready=
        if [ "${KL_LIGHT_HOLD_SCRIPTLET:-1}" = 1 ]; then
            isolate_dir="/var/run/kindle-legado-isolate.$$"
            rm -rf "$isolate_dir" 2>/dev/null || :
            if mkdir -m 700 "$isolate_dir" 2>/dev/null; then
                isolate_ready="$isolate_dir/ready"
            else
                isolate_dir=
            fi
        fi
        nice_prefix=
        nice_boost=0
        cpu_count=1
        if [ -r /proc/cpuinfo ]; then
            cpu_count=$(awk '/^processor[[:space:]]*:/ { n++ } END { print n + 0 }' /proc/cpuinfo 2>/dev/null || echo 1)
        fi
        if [ "${cpu_count:-1}" -ge 2 ] && nice -n -8 true 2>/dev/null; then
            nice_prefix='nice -n -8'
            nice_boost=1
        fi
        setsid $nice_prefix sh -c '
            trap "" HUP
            ready=$1
            boost=$2
            shift 2
            if [ -n "$ready" ]; then
                export KL_LIGHT_ISOLATE_READY="$ready"
                export KL_LIGHT_RELEASE_ON_FRAME=1
            fi
            export KL_LIGHT_NICE_BOOST="$boost"
            read -r up _ </proc/uptime 2>/dev/null || up=?
            echo "Kindle-Legado: light isolation detached without waiting for document launcher uptime=$up"
            export KL_DOCUMENT_LAUNCH=resume
            export KL_LIGHT_FAST_DETACH=1
            exec /bin/sh "$@"
        ' sh "$isolate_ready" "$nice_boost" "$ROOT/start.sh" "$@" >> "$PRIVATE/launch.log" 2>&1 </dev/null &
        if [ -n "$isolate_ready" ]; then
            wait_i=0
            while [ "$wait_i" -lt 175 ] && [ ! -f "$isolate_ready" ]; do
                if usleep 20000 2>/dev/null; then wait_i=$((wait_i + 1))
                else sleep 1; wait_i=$((wait_i + 50)); fi
            done
            rm -rf "$isolate_dir" 2>/dev/null || :
        fi
        exit 0
    fi
    # Scriptlets stops its host and refreshes stock after the document exits.
    setsid sh -c '
        trap "" HUP
        remaining=50
        while pidof sh_integration_launcher >/dev/null 2>&1; do
            if [ "$remaining" -le 0 ]; then
                echo "Kindle-Legado: document launcher is still active"
                exit 1
            fi
            if usleep 100000 2>/dev/null; then
                remaining=$((remaining - 1))
            else
                sleep 1
                remaining=$((remaining - 10))
            fi
        done
        echo "Kindle-Legado: document launcher released the screen"
        export KL_DOCUMENT_LAUNCH=resume
        exec /bin/sh "$@"
    ' sh "$ROOT/start.sh" "$@" >> "$PRIVATE/launch.log" 2>&1 </dev/null &
    exit 0
fi
unset KL_DOCUMENT_LAUNCH
read -r _kl_up_enter _ </proc/uptime 2>/dev/null || _kl_up_enter=?
trap '[ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || :' EXIT

target=kindlepw2
if [ -e /lib/ld-linux-armhf.so.3 ]; then target=kindlehf; fi
executables='kindle-legado device-info framework-session fb-session fsr-session screen-refresh'
scripts='kindle-session.sh portable-session.sh power-ready.lua usb-state.sh open-reader.sh wifi-upload-firewall.sh'
power_scripts='power-session.sh power-guard.sh portable-power-session.sh platform.sh'
RUNTIME="$ROOT"
KL_USB_STORAGE=0
case "$ROOT" in /mnt/us/*) RUNTIME=/var/run/kindle-legado-runtime; KL_USB_STORAGE=1 ;; esac
bin="$RUNTIME/bin/$target"
export ROOT RUNTIME KL_USB_STORAGE

if [ "$RUNTIME" != "$ROOT" ]; then
    [ ! -L "$RUNTIME" ] || fail 'invalid runtime path'
    if [ -e "$RUNTIME" ]; then
        [ -d "$RUNTIME" ] && [ "$(stat -c %u "$RUNTIME")" = 0 ] || fail 'invalid runtime owner'
    fi
fi

# A detached session can recover only its own journal.
export KL_CORE_GUARD_DIR="$GUARD"
export KL_CORE_RUN_ROOT="$PRIVATE/runs"
export KL_CORE_PRIVATE_DIR="$PRIVATE"
export KL_CORE_WARM_SNAPSHOT_ROOT="$PRIVATE/stock-frames"
export KL_STAGED_PAGE_DECODER="$PRIVATE/runtime-kindle-pages"
export KL_STAGED_BINARIES="$PRIVATE/runtime-bin"
export KL_RUNTIME_OVERFLOW=/dev/shm/kindle-legado-runtime-bin
if [ -L "$GUARD/pending" ]; then fail 'invalid shared recovery pointer'; fi
if [ -f "$GUARD/pending" ]; then
    pending=$(cat "$GUARD/pending") || fail 'cannot inspect pending recovery'
    case "$pending" in
        "$KL_CORE_RUN_ROOT"/*) ;;
        *) fail 'another reading application owns the recovery journal' ;;
    esac
fi
if [ -e /var/run/weread-session/pending ]; then
    fail 'another reading session requires recovery'
fi
# Avoid simultaneous display and input ownership on devices with another reader.
if [ ! -f /mnt/us/koreader/koreader.sh ] && [ ! -f /var/tmp/koreader.sh ]; then
    if pidof reader.lua weread_ui >/dev/null 2>&1 ||
       [ -e /mnt/us/weread/runs/active ] || [ -e /mnt/us/wrdev/runs/active ]; then
        fail 'another reading application is active'
    fi
elif koreader_active || pidof weread_ui > /dev/null 2>&1 ||
    [ -e /mnt/us/weread/runs/active ] || [ -e /mnt/us/wrdev/runs/active ]; then
    fail 'another reading application is active'
fi

stage_binary() {
    source="$ROOT/bin/$target/$1"
    staged="$temporary/bin/$target/$1"
    alternate=$2
    bytes=$(stat -Lc %s "$source") || return 1
    free_kib=$(df -Pk "$temporary" 2>/dev/null | awk 'NR == 2 { print $4 }')
    # Leave 1 MiB for the recovery journal and other users of /var.
    if { [ -z "$free_kib" ] || [ "$free_kib" -ge "$(( (bytes + 4095) / 4096 * 4 + 1024 ))" ]; } &&
        cp "$source" "$staged" 2>/dev/null; then
        chmod 700 "$staged"
        return $?
    fi
    rm -f "$staged" && mkdir -p "${alternate%/*}" &&
        cp "$source" "$alternate" && chmod 700 "$alternate" && ln -s "$alternate" "$staged"
}

write_pages_wrapper() {
    wrapper="$1/kindle-pages"
    cat > "$wrapper" <<EOF || return 1
#!/bin/sh
# Lazily stage the fixed-page decoder on first PDF/fixed-EPUB request.
# Keep stdout strictly silent so raster/metadata streams stay intact.
set -eu
src='$ROOT/bin/$target/kindle-pages'
runtime='$RUNTIME'
local_bin='$RUNTIME/bin/$target/.kindle-pages.bin'
fallback='$KL_STAGED_PAGE_DECODER'
overflow='$KL_RUNTIME_OVERFLOW'
lock="\$runtime/.kindle-pages.lock"
stage_to() {
    dest=\$1
    dir=\${dest%/*}
    mkdir -p "\$dir" >/dev/null 2>&1 || return 1
    tmp="\$dest.tmp.\$\$"
    if cp "\$src" "\$tmp" >/dev/null 2>&1 && chmod 700 "\$tmp" >/dev/null 2>&1 && mv "\$tmp" "\$dest" >/dev/null 2>&1; then
        return 0
    fi
    rm -f "\$tmp" >/dev/null 2>&1 || :
    return 1
}
real=
exec 9>"\$lock"
flock -x 9
if [ -x "\$local_bin" ]; then
    real=\$local_bin
elif [ -x "\$fallback" ]; then
    real=\$fallback
elif [ -x "\$overflow/kindle-pages.bin" ]; then
    real="\$overflow/kindle-pages.bin"
else
    bytes=\$(stat -Lc %s "\$src" 2>/dev/null || echo 0)
    need_kib=\$(( (bytes + 4095) / 4096 * 4 + 1024 ))
    free_kib=\$(df -Pk "\$runtime" 2>/dev/null | awk 'NR == 2 { print \$4 }')
    if [ -n "\$free_kib" ] && [ "\$free_kib" -ge "\$need_kib" ] && stage_to "\$local_bin"; then
        real=\$local_bin
    else
        free_fb=\$(df -Pk "\${fallback%/*}" 2>/dev/null | awk 'NR == 2 { print \$4 }')
        if [ -n "\$free_fb" ] && [ "\$free_fb" -ge "\$need_kib" ] && stage_to "\$fallback"; then
            real=\$fallback
        elif mkdir -m 700 "\$overflow" >/dev/null 2>&1 || [ -d "\$overflow" ]; then
            probe="\$overflow/.pages-probe.\$\$"
            free_ov=\$(df -Pk "\$overflow" 2>/dev/null | awk 'NR == 2 { print \$4 }')
            if [ -n "\$free_ov" ] && [ "\$free_ov" -ge "\$need_kib" ] &&
                printf '#!/bin/sh\nexit 0\n' > "\$probe" 2>/dev/null &&
                chmod 700 "\$probe" >/dev/null 2>&1 && "\$probe" >/dev/null 2>&1; then
                rm -f "\$probe" >/dev/null 2>&1 || :
                if stage_to "\$overflow/kindle-pages.bin"; then
                    real="\$overflow/kindle-pages.bin"
                fi
            else
                rm -f "\$probe" >/dev/null 2>&1 || :
            fi
        fi
    fi
fi
[ -n "\$real" ] || { echo 'kindle-pages: cannot stage fixed-page decoder' >&2; exit 1; }
exec 9>&-
exec "\$real" "\$@"
EOF
    chmod 700 "$wrapper"
}

stage_worker_background() {
    src="$ROOT/bin/$target/kindle-worker"
    dest_dir="$RUNTIME/bin/$target"
    final="$dest_dir/kindle-worker"
    tmp="$dest_dir/.kindle-worker.tmp"
    bytes=$(stat -Lc %s "$src") || return 1
    need_kib=$(( (bytes + 4095) / 4096 * 4 + 1024 ))
    free_kib=$(df -Pk "$RUNTIME" 2>/dev/null | awk 'NR == 2 { print $4 }')
    cp_cmd=cp
    if command -v nice >/dev/null 2>&1; then
        if [ "${KL_LIGHT_NICE_BOOST:-0}" = 1 ]; then
            cp_cmd='nice -n 18 cp'
        else
            cp_cmd='nice -n 10 cp'
        fi
    fi
    if [ -n "$free_kib" ] && [ "$free_kib" -ge "$need_kib" ] &&
        $cp_cmd "$src" "$tmp" 2>/dev/null && chmod 700 "$tmp" && mv "$tmp" "$final"; then
        return 0
    fi
    rm -f "$tmp" 2>/dev/null || :
    staged_binaries=$KL_STAGED_BINARIES
    if mkdir -m 700 "$KL_RUNTIME_OVERFLOW" 2>/dev/null || [ -d "$KL_RUNTIME_OVERFLOW" ]; then
        probe="$KL_RUNTIME_OVERFLOW/.worker-probe.$$"
        overflow_kib=$(df -Pk "$KL_RUNTIME_OVERFLOW" 2>/dev/null | awk 'NR == 2 { print $4 }')
        if [ -n "$overflow_kib" ] && [ "$overflow_kib" -ge "$need_kib" ] &&
            printf '#!/bin/sh\nexit 0\n' > "$probe" &&
            chmod 700 "$probe" && "$probe" >/dev/null 2>&1; then
            staged_binaries=$KL_RUNTIME_OVERFLOW
        fi
        rm -f "$probe" 2>/dev/null || :
    fi
    mkdir -p "$staged_binaries" &&
        $cp_cmd "$src" "$staged_binaries/.kindle-worker.tmp" &&
        chmod 700 "$staged_binaries/.kindle-worker.tmp" &&
        mv "$staged_binaries/.kindle-worker.tmp" "$staged_binaries/kindle-worker" &&
        ln -sf "$staged_binaries/kindle-worker" "$final" || return 1
    for name in kindle-mobi kindle-pages; do
        [ -x "$dest_dir/$name" ] && [ ! -e "$staged_binaries/$name" ] || continue
        ln -s "$dest_dir/$name" "$staged_binaries/$name" || return 1
    done
    return 0
}

start_worker_staging() {
    KL_WORKER_STAGE_LOCK=''
    [ "$RUNTIME" != "$ROOT" ] || return 0
    [ "${1:-}" != --recover ] || return 0
    [ -r "$ROOT/bin/$target/kindle-worker" ] || return 0
    [ ! -e "$bin/kindle-worker" ] && [ ! -L "$bin/kindle-worker" ] || return 0
    lock="$RUNTIME/.worker-stage.lock"
    rm -f "$RUNTIME/.worker-stage.rc" || return 1
    exec 8>"$lock"
    flock -x 8
    (
        trap '' HUP
        rc=0
        stage_worker_background || rc=$?
        printf '%s\n' "$rc" > "$RUNTIME/.worker-stage.rc" 2>/dev/null || :
        exit "$rc"
    ) </dev/null >/dev/null 2>&1 &
    # Keep fd 9 in the child until publication, even if the launcher dies.
    exec 8>&-
    KL_WORKER_STAGE_LOCK="$lock"
    export KL_WORKER_STAGE_LOCK
}

stage_runtime() {
    [ "$RUNTIME" != "$ROOT" ] || return 0
    # The runtime lock also serializes cleanup of any unpublished copy.
    temporary="${RUNTIME}.stage"
    rm -rf "$RUNTIME" "$temporary" "$KL_STAGED_BINARIES" "$KL_RUNTIME_OVERFLOW" &&
        rm -f "$KL_STAGED_PAGE_DECODER" || return 1
    if (
        set -e
        staged_dir="$temporary/bin/$target"
        mkdir -p "$staged_dir" || exit 1
        set --
        for name in $scripts $power_scripts; do set -- "$@" "$ROOT/bin/$name"; done
        cp "$@" "$temporary/bin/" && chmod 700 "$temporary/bin/"* || exit 1
        cp "$ROOT/preflight.sh" "$ROOT/start.sh" "$temporary/" || exit 1
        # Stage only core executables synchronously (~3.5 MB). kindle-pages is
        # staged lazily on first fixed-page request, and kindle-worker stages
        # asynchronously in the background while session/power prep runs.
        binaries=$executables
        if [ -f "$ROOT/bin/$target/kindle-mobi" ]; then binaries="$binaries kindle-mobi"; fi
        set --
        for name in $binaries; do set -- "$@" "$ROOT/bin/$target/$name"; done
        target_kib=$(stat -Lc %s "$@" | awk -v count="$#" '
            { kib += int(($1 + 4095) / 4096) * 4 }
            END { if (NR == count) print kib }')
        free_kib=$(df -Pk "$temporary" 2>/dev/null | awk 'NR == 2 { print $4 }')
        if [ -n "$target_kib" ] && [ -n "$free_kib" ] &&
            [ "$free_kib" -ge "$((target_kib + 1024))" ] &&
            cp "$@" "$staged_dir/" 2>/dev/null && chmod 700 "$staged_dir/"*; then
            if [ -f "$ROOT/bin/$target/kindle-pages" ]; then
                write_pages_wrapper "$staged_dir" || exit 1
            fi
            mv "$temporary" "$RUNTIME"
            exit $?
        fi
        rm -f "$staged_dir/"* || exit 1
        staged_binaries=$KL_STAGED_BINARIES
        # /var and /var/local can both be too small for the core install.
        # Check that shared memory can execute files before using it as overflow.
        if mkdir -m 700 "$KL_RUNTIME_OVERFLOW" 2>/dev/null; then
            probe="$KL_RUNTIME_OVERFLOW/probe"
            overflow_kib=$(df -Pk "$KL_RUNTIME_OVERFLOW" | awk 'NR == 2 { print $4 }')
            if [ -n "$target_kib" ] && [ "${overflow_kib:-0}" -gt "$target_kib" ] &&
                printf '#!/bin/sh\nexit 0\n' > "$probe" &&
                chmod 700 "$probe" && "$probe" >/dev/null 2>&1; then
                staged_binaries=$KL_RUNTIME_OVERFLOW
            fi
            rm -f "$probe" || exit 1
        fi
        for name in $executables; do
            stage_binary "$name" "$staged_binaries/$name" || exit 1
        done
        if [ -f "$ROOT/bin/$target/kindle-mobi" ]; then
            stage_binary kindle-mobi "$staged_binaries/kindle-mobi" || exit 1
        fi
        if [ -f "$ROOT/bin/$target/kindle-pages" ]; then
            write_pages_wrapper "$staged_dir" || exit 1
        fi
        mv "$temporary" "$RUNTIME"
    ); then
        return 0
    fi
    rm -rf "$temporary" "$KL_STAGED_BINARIES" "$KL_RUNTIME_OVERFLOW"
    rm -f "$KL_STAGED_PAGE_DECODER"
    return 1
}

prepare_data() (
    data="$ROOT/data"
    entries='source-state progress position.json book-position.json'
    [ ! -L "$data" ] || exit 1
    # Recover an interrupted local restore before normal first-run migration.
    fallback="$ROOT/backups/before-restore"
    pending_restore="$ROOT/backups/.restore-pending"
    if [ ! -L "$ROOT/backups" ] && [ -f "$pending_restore" ] && [ ! -L "$pending_restore" ]; then
        if [ ! -e "$data" ]; then
            [ ! -L "$fallback" ] && [ -d "$fallback/source-state" ] && mv "$fallback" "$data" || exit 1
        fi
        rm -f "$pending_restore" || exit 1
    fi
    if [ ! -d "$data" ]; then
        [ ! -e "$data" ] || exit 1
        staging=$(mktemp -d "$ROOT/.data-migrate.XXXXXX") || exit 1
        trap 'rm -rf "$staging"' EXIT
        for entry in $entries; do
            source="$PRIVATE/$entry"
            if [ ! -e "$source" ] && [ ! -L "$source" ]; then continue; fi
            special=$(find "$source" ! -type d ! -type f) || exit 1
            [ -z "$special" ] || exit 1
            cp -R "$source" "$staging/$entry" && diff -qr "$source" "$staging/$entry" >/dev/null || exit 1
            touch "$staging/.legacy-imported" || exit 1
        done
        [ ! -e "$data" ] && mv "$staging" "$data" || exit 1
    fi

    # Only retire old files after publishing a verified copy. On retry, an
    # existing USB copy with different contents has priority and is left intact.
    marker="$data/.legacy-imported"
    [ -f "$marker" ] && [ ! -L "$marker" ] || exit 0
    sync || exit 1
    remaining=0
    for entry in $entries; do
        source="$PRIVATE/$entry"
        retired="$PRIVATE/.migrated-$entry"
        rm -rf "$retired" || exit 1
        if [ ! -e "$source" ] && [ ! -L "$source" ]; then continue; fi
        special=$(find "$source" "$data/$entry" ! -type d ! -type f 2>/dev/null) || special=missing
        if [ -z "$special" ] && diff -qr "$source" "$data/$entry" >/dev/null; then
            mv "$source" "$retired" && rm -rf "$retired" || exit 1
        else
            remaining=1
        fi
    done
    if [ "$remaining" = 0 ]; then rm -f "$marker" || exit 1; fi
)

discard_interrupted_writes() (
    # The runtime lock is held and any previous session has been recovered.
    cd "$ROOT/data" || exit 1
    export LC_ALL=C
    hex='[0-9a-f]'
    hex4=$hex$hex$hex$hex
    hex8=$hex4$hex4
    hash=$hex8$hex8$hex8$hex8
    uuid=$hex8-$hex4-$hex4-$hex4-$hex8$hex4
    cache_temp="$hash.$uuid.tmp"
    letter='[0-9A-Za-z]'
    bookmark_temp="tmp.$letter$letter$letter$letter$letter$letter"
    find . -maxdepth 1 \( -name "position.json.$bookmark_temp" -o -name "book-position.json.$bookmark_temp" \
        -o -name "reader-style.conf.$bookmark_temp" -o -name "paragraph-comments.$bookmark_temp" \) \
        -type f -exec rm -f {} \; || exit 1
    if [ -d books ] && [ ! -L books ]; then
        rm -rf books/.importing books/.wifi-upload || exit 1
    fi
    if [ -d progress ] && [ ! -L progress ]; then
        find progress -maxdepth 1 \( -name "$hash.json.$bookmark_temp" -o -name "$hash.$hash.json.$bookmark_temp" \
            -o -name "$hash.json.download.$bookmark_temp" -o -name "$hash.$hash.json.download.$bookmark_temp" \
            -o -name "$hash.switch.tmp" -o -name "$hash.$hash.switch.tmp" \) \
            -type f -exec rm -f {} \; || exit 1
    fi
    [ -d source-state ] && [ ! -L source-state ] || exit 0
    if [ -f source-state/kindle-shelf.new ] && [ ! -L source-state/kindle-shelf.new ]; then
        rm -f source-state/kindle-shelf.new || exit 1
    fi
    if [ -f source-state/kindle-shelf-removed.new ] && [ ! -L source-state/kindle-shelf-removed.new ]; then
        rm -f source-state/kindle-shelf-removed.new || exit 1
    fi
    cd source-state || exit 1
    find . -maxdepth 1 -name "shelf-columns.$bookmark_temp" -type f -exec rm -f {} \; || exit 1
    [ -d reader ] && [ ! -L reader ] || exit 0
    if [ -d reader/sources ] && [ ! -L reader/sources ] &&
       [ -d reader/sources/legado-json ] && [ ! -L reader/sources/legado-json ]; then
        find reader/sources/legado-json -xdev -maxdepth 1 -name "*-$hex8$hex4.legado.$uuid.tmp" \
            -type f -exec rm -f {} \; || exit 1
    fi
    if [ -d reader/cache ] && [ ! -L reader/cache ] && [ -d reader/cache/chapters ] && [ ! -L reader/cache/chapters ]; then
        find reader/cache/chapters -xdev -mindepth 3 -maxdepth 3 -name "$cache_temp" \
            -type f -exec rm -f {} \; || exit 1
    fi
    if [ -d reader/cache ] && [ ! -L reader/cache ] && [ -d reader/cache/covers ] && [ ! -L reader/cache/covers ]; then
        find reader/cache/covers -xdev -maxdepth 1 -name "$hash.$uuid.part" -type f -exec rm -f {} \; || exit 1
    fi
    if [ -d reader/data ] && [ ! -L reader/data ]; then
        find reader/data -xdev -mindepth 3 -maxdepth 3 -path "reader/data/*/chapters/$cache_temp" \
            -type f -exec rm -f {} \;
    fi
)

recovering=0
if [ -f "$GUARD/pending" ] || [ -d "$PRIVATE/runs/active" ]; then recovering=1; fi

# Application update transaction. The launcher owns FD 9 and the stock UI is
# still active. Never swap a running session's recovery tools.
apply_upgrade() (
    cd "$update/ready" || exit 1
    [ ! -L "$update/ready" ] && [ -s "$PRIVATE/update.ready" ] || exit 1
    # Reject added files as well as modified ones, including USB-side links.
    [ -z "$(find . ! -type d ! -type f -print)" ] || exit 1
    count=$(find . -type f | wc -l)
    [ "$((count + 1))" -eq "$(wc -l < "$PRIVATE/update.ready")" ] || exit 1
    sha256sum -c "$PRIVATE/update.ready" >/dev/null || exit 1
    /bin/sh -n start.sh && /bin/sh -n preflight.sh || exit 1
    mkdir "$previous" && cp "$ROOT/start.sh" "$previous/start.sh" || exit 1
    mv "$PRIVATE/update.ready" "$PRIVATE/update.applying" && sync || exit 1
    for part in bin assets licenses preflight.sh VERSION; do
        mv "$ROOT/$part" "$previous/$part" && mv "$part" "$ROOT/$part" || exit 1
    done
    # The entry point must always exist, even between two system calls.
    mv -f start.sh "$ROOT/start.sh" && sync &&
        mv "$PRIVATE/update.applying" "$PRIVATE/update.testing" && sync
)

restore_upgrade() (
    [ -d "$previous" ] && [ ! -L "$previous" ] || exit 1
    for part in bin assets licenses preflight.sh VERSION; do
        if [ -e "$previous/$part" ]; then
            rm -rf "$ROOT/$part" && mv "$previous/$part" "$ROOT/$part" || exit 1
        fi
    done
    if [ -f "$previous/start.sh" ]; then
        mv -f "$previous/start.sh" "$ROOT/start.sh" || exit 1
    fi
    sync && rm -f "$PRIVATE/update.testing" "$PRIVATE/update.applying" &&
        rm -rf "$previous" "$update/ready" && sync
)

update="$ROOT/.app-update"
previous="$update/previous"
if [ -z "${1:-}" ] && [ "$recovering" = 0 ] && [ ! -L "$update" ] && [ -d "$update" ]; then
    # A cancelled download may have stopped before the worker could close it.
    rm -f "$update/install.zip.part" 2>/dev/null || :
    if [ "${KL_UPDATE_TRIAL:-}" = 1 ]; then
        : # Re-entered through the new start.sh, with the same session lock.
    elif [ -e "$PRIVATE/update.testing" ] || [ -e "$PRIVATE/update.applying" ]; then
        restore_upgrade || fail 'cannot restore previous application'
        export KL_UPDATE_FAILED=1
        echo 'Kindle-Legado: previous version restored' >> "$PRIVATE/launch.log"
        export KL_DOCUMENT_LAUNCH=resume
        exec /bin/sh "$ROOT/start.sh"
    else
        # A successful first frame retires the previous installation.
        rm -rf "$previous" && rm -f "$PRIVATE/update.passed"
        if [ -f "$PRIVATE/update.ready" ]; then
            if [ "$(sh "$ROOT/bin/usb-state.sh" --storage-safe)" = 0 ]; then
                if apply_upgrade >> "$PRIVATE/launch.log" 2>&1; then
                    export KL_DOCUMENT_LAUNCH=resume KL_UPDATE_TRIAL=1
                    exec /bin/sh "$ROOT/start.sh"
                fi
                if [ -e "$PRIVATE/update.applying" ] || [ -e "$PRIVATE/update.testing" ]; then
                    restore_upgrade || fail 'incomplete application update'
                fi
                export KL_UPDATE_FAILED=1
                echo 'Kindle-Legado: update rejected' >> "$PRIVATE/launch.log"
                rm -f "$PRIVATE/update.ready"
                rm -rf "$update/ready" "$previous"
            fi
        else
            rm -rf "$update/ready"
            rmdir "$update" 2>/dev/null || :
        fi
    fi
fi
# End application update transaction.

# Check every helper, not just the two main binaries. Compare sizes in one
# stat call so cache hits do not read the worker or the page decoder again.
cached_runtime_valid() {
    dest=$1
    [ -d "$dest" ] && [ ! -L "$dest" ] && [ ! -L "$dest/bin" ] &&
        [ ! -L "$dest/bin/$target" ] && [ -f "$dest/.manifest" ] &&
        [ ! -L "$dest/.manifest" ] && [ "$(cat "$dest/.manifest")" = "$manifest_sig" ] || return 1
    set -- "$dest/start.sh" "$dest/preflight.sh"
    for name in $scripts $power_scripts; do set -- "$@" "$dest/bin/$name"; done
    for name in $cached_exes; do set -- "$@" "$dest/bin/$target/$name"; done
    for f in "$@"; do
        [ -f "$f" ] && [ ! -L "$f" ] && [ -s "$f" ] && [ -r "$f" ] || return 1
        case "$f" in "$dest/bin/"*) [ -x "$f" ] || return 1 ;; esac
    done
    actual_sizes=$(stat -Lc %s "$@" 2>/dev/null) || return 1
    [ "$actual_sizes" = "$source_sizes" ] || return 1
    if [ -f "$ROOT/bin/$target/kindle-pages" ]; then
        decoder="$dest/bin/$target/kindle-pages"
        [ -f "$decoder" ] && [ ! -L "$decoder" ] && [ -s "$decoder" ] &&
            [ -x "$decoder" ] && sh -n "$decoder" || return 1
    fi
    return 0
}

stage_cached_runtime() {
    KL_RUNTIME_CACHED=0
    [ "$RUNTIME" != "$ROOT" ] && [ -z "${KL_CORE_RELEASE_TEST_FS:-}" ] || return 1
    CACHE_RT="$PRIVATE/cached-runtime"
    stage_dir="${CACHE_RT}.stage"
    previous_rt="${CACHE_RT}.previous"
    [ ! -L "$CACHE_RT" ] && [ ! -L "$previous_rt" ] || return 1
    # Recover a power loss between the two renames under runtime.lock.
    if [ ! -e "$CACHE_RT" ] && [ -d "$previous_rt" ]; then
        mv "$previous_rt" "$CACHE_RT" || return 1
    fi
    rm -rf "$stage_dir" || return 1
    cached_exes="$executables kindle-worker"
    if [ -f "$ROOT/bin/$target/kindle-mobi" ]; then cached_exes="$cached_exes kindle-mobi"; fi
    set -- "$ROOT/start.sh" "$ROOT/preflight.sh"
    for name in $scripts $power_scripts; do set -- "$@" "$ROOT/bin/$name"; done
    for name in $cached_exes; do set -- "$@" "$ROOT/bin/$target/$name"; done
    source_sizes=$(stat -Lc %s "$@" 2>/dev/null) || return 1
    if [ -f "$ROOT/bin/$target/kindle-pages" ]; then set -- "$@" "$ROOT/bin/$target/kindle-pages"; fi
    manifest_sig=$(stat -Lc %s:%Y "$@" 2>/dev/null) || return 1
    version=$(cat "$ROOT/VERSION" 2>/dev/null || :)
    manifest_sig="v4|$ROOT|$target|$version|$cached_exes|$manifest_sig"
    # The lazy decoder and temporary script state must never cross installs.
    rm -rf "$KL_RUNTIME_TMP" "$KL_RUNTIME_OVERFLOW" && rm -f "$KL_STAGED_PAGE_DECODER" || return 1
    if [ "${KL_UPDATE_TRIAL:-0}" != 1 ] && [ -d "$CACHE_RT" ] &&
       [ "$(stat -c %u "$CACHE_RT" 2>/dev/null || echo 1)" = 0 ] &&
       cached_runtime_valid "$CACHE_RT"; then
        rm -rf "$previous_rt" || return 1
    else
        free_kib=$(df -Pk "$PRIVATE" 2>/dev/null | awk 'NR == 2 { print $4 }')
        case "$free_kib" in ''|*[!0-9]*) return 1 ;; esac
        [ "$free_kib" -ge 65536 ] || return 1
        # An if condition masks errexit in several shells, including ash.
        if ! (
            staged_bin="$stage_dir/bin/$target"
            mkdir -p "$staged_bin" || exit 1
            probe="$stage_dir/.exec-probe"
            printf '#!/bin/sh\nexit 0\n' > "$probe" && chmod 700 "$probe" &&
                "$probe" >/dev/null 2>&1 && rm -f "$probe" || exit 1
            set --
            for name in $scripts $power_scripts; do set -- "$@" "$ROOT/bin/$name"; done
            cp "$@" "$stage_dir/bin/" && chmod 700 "$stage_dir/bin/"* || exit 1
            cp "$ROOT/preflight.sh" "$ROOT/start.sh" "$stage_dir/" || exit 1
            set --
            for name in $cached_exes; do set -- "$@" "$ROOT/bin/$target/$name"; done
            cp "$@" "$staged_bin/" && chmod 700 "$staged_bin/"* || exit 1
            if [ -f "$ROOT/bin/$target/kindle-pages" ]; then
                RUNTIME="$KL_RUNTIME_TMP"
                write_pages_wrapper "$staged_bin" || exit 1
            fi
            printf '%s\n' "$manifest_sig" > "$stage_dir/.manifest" &&
                chmod 600 "$stage_dir/.manifest" && cached_runtime_valid "$stage_dir" || exit 1
        ); then
            rm -rf "$stage_dir"
            return 1
        fi
        rm -rf "$previous_rt" || return 1
        if [ -e "$CACHE_RT" ]; then mv "$CACHE_RT" "$previous_rt" || return 1; fi
        if ! mv "$stage_dir" "$CACHE_RT"; then
            if [ -d "$previous_rt" ]; then mv "$previous_rt" "$CACHE_RT" || :; fi
            rm -rf "$stage_dir"
            return 1
        fi
        rm -rf "$previous_rt" || :
    fi
    RUNTIME="$CACHE_RT"
    bin="$RUNTIME/bin/$target"
    KL_RUNTIME_CACHED=1
    return 0
}

light_preflight() {
    mkdir -p "$KL_RUNTIME_TMP" && chmod 700 "$KL_RUNTIME_TMP" || return 1
    pf_dir="$KL_RUNTIME_TMP/pf.$$"
    rm -rf "$pf_dir" && mkdir -p "$pf_dir" || return 1
    ( lipc-get-prop -s com.lab126.powerd state > "$pf_dir/power" 2>/dev/null; printf '%s\n' "$?" > "$pf_dir/power.rc" ) 9>&- & pf0=$!
    ( lipc-get-prop -i com.lab126.powerd preventScreenSaver > "$pf_dir/prevss" 2>/dev/null; printf '%s\n' "$?" > "$pf_dir/prevss.rc" ) 9>&- & pf1=$!
    ( initctl status lab126_gui > "$pf_dir/gui" 2>/dev/null; printf '%s\n' "$?" > "$pf_dir/gui.rc" ) 9>&- & pf2=$!
    ( sh "$RUNTIME/bin/usb-state.sh" --storage-safe > "$pf_dir/storage" 2>/dev/null; printf '%s\n' "$?" > "$pf_dir/storage.rc" ) 9>&- & pf3=$!
    ( initctl status framework_setup > "$pf_dir/setup" 2>&1 || : ) 9>&- & pf4=$!
    volumd_ok=1
    pidof volumd >/dev/null 2>&1 || volumd_ok=0
    # Only join probes, not the concurrent worker copy.
    for job in "$pf0" "$pf1" "$pf2" "$pf3" "$pf4"; do wait "$job" || :; done
    power_rc=$(cat "$pf_dir/power.rc" 2>/dev/null || echo 1)
    power=$(cat "$pf_dir/power" 2>/dev/null || :)
    prevss_rc=$(cat "$pf_dir/prevss.rc" 2>/dev/null || echo 1)
    prevss=$(cat "$pf_dir/prevss" 2>/dev/null || :)
    gui_rc=$(cat "$pf_dir/gui.rc" 2>/dev/null || echo 1)
    gui=$(cat "$pf_dir/gui" 2>/dev/null || :)
    storage_rc=$(cat "$pf_dir/storage.rc" 2>/dev/null || echo 1)
    storage=$(cat "$pf_dir/storage" 2>/dev/null || :)
    setup_status=$(cat "$pf_dir/setup" 2>/dev/null || :)
    rm -rf "$pf_dir"
    [ "$power_rc" = 0 ] || return 1
    [ "$power" = active ] || { printf 'kindle-legado light preflight: Kindle is not awake (%s)\n' "$power" >> "$PRIVATE/launch.log"; return 1; }
    [ "$gui_rc" = 0 ] || return 1
    case "$gui" in 'lab126_gui start/running'*) ;; *) printf 'kindle-legado light preflight: stock GUI not ready (%s)\n' "$gui" >> "$PRIVATE/launch.log"; return 1 ;; esac
    [ "$volumd_ok" = 1 ] || { printf 'kindle-legado light preflight: volumd not running\n' >> "$PRIVATE/launch.log"; return 1; }
    [ "$storage_rc" = 0 ] || return 1
    [ "$storage" = 0 ] || { printf 'kindle-legado light preflight: storage exported or unavailable\n' >> "$PRIVATE/launch.log"; return 1; }
    KL_LIGHT_PREV_SS=
    if [ "$prevss_rc" = 0 ]; then
        case "$prevss" in 0|1) KL_LIGHT_PREV_SS=$prevss ;; esac
    fi
    export KL_LIGHT_PREV_SS
    case "$setup_status" in
        'framework_setup stop/waiting'|*'Unknown job: framework_setup')
            read -r up _ </proc/uptime 2>/dev/null || up=?
            printf 'light_preflight=pass model=%s cached=%s prevss=%s t_enter=%s t_pf0=%s uptime=%s\n' "$KL_CORE_DEVICE_MODEL" "$KL_RUNTIME_CACHED" "${KL_LIGHT_PREV_SS:-?}" "${_kl_up_enter:-?}" "${_kl_up_pf0:-?}" "$up" >> "$PRIVATE/launch.log"
            KL_LIGHT_PREFLIGHT_OK=1
            export KL_LIGHT_PREFLIGHT_OK
            return 0
            ;;
        *)
            KL_PREFLIGHT_PROFILE_VERIFIED="$PROFILE_VERIFIED" sh "$RUNTIME/preflight.sh" >> "$PRIVATE/launch.log" 2>&1 || return 1
            KL_LIGHT_PREFLIGHT_OK=1
            export KL_LIGHT_PREFLIGHT_OK
            return 0
            ;;
    esac
}

KL_RUNTIME_TMP=/var/run/kindle-legado-runtime-tmp
LIGHT_REQ=0
unset KL_LIGHT_PREFLIGHT_OK KL_LIGHT_PREV_SS KL_FAST_START_FILE
if [ "$recovering" = 0 ] && light_mode_requested "${1:-}"; then LIGHT_REQ=1; fi
if [ "$recovering" = 0 ] || [ ! -x "$bin/framework-session" ]; then
    # USB user storage can be mounted noexec. Light mode reuses a checked ext4
    # cache under /var/local so subsequent launches can skip the large copies.
    # Reclaim it on the next normal launch after opt-out. Never remove files
    # while an existing recovery journal may still need them.
    if [ "$recovering" = 0 ] && [ "$LIGHT_REQ" = 0 ] && [ ! -e "$PRIVATE/experimental-fast-start" ]; then
        for cache in "$PRIVATE/cached-runtime" "$PRIVATE/cached-runtime.stage" "$PRIVATE/cached-runtime.previous"; do
            if [ -d "$cache" ] && [ ! -L "$cache" ]; then rm -rf "$cache" || :; fi
        done
    fi
    if [ "$LIGHT_REQ" = 1 ] && stage_cached_runtime; then
        :
    else
        KL_RUNTIME_CACHED=0
        # Stage only the selected ABI and its helpers on executable storage.
        # Fonts and inbox files stay on USB.
        stage_runtime || fail 'cannot prepare native runtime'
    fi
fi
KL_RUNTIME_CACHED=${KL_RUNTIME_CACHED:-0}
export KL_RUNTIME_CACHED KL_RUNTIME_TMP
runtime_cleanup='
    [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && [ ! -d "$KL_CORE_RUN_ROOT/active" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || :
    [ ! -d "$KL_CORE_RUN_ROOT/active" ] || exit 0
    pending="$KL_CORE_GUARD_DIR/pending"
    if [ -e "$pending" ] || [ -L "$pending" ]; then
        [ -f "$pending" ] && [ ! -L "$pending" ] || exit 0
        if owner=$(cat "$pending" 2>/dev/null); then
            case "$owner" in
                "$KL_CORE_RUN_ROOT"/*) exit 0 ;;
                /*) ;; # A different reader does not use our runtime.
                *) exit 0 ;;
            esac
        elif [ -e "$pending" ] || [ -L "$pending" ]; then
            exit 0
        fi
    fi
    # The runner and its watchdog may not be parents of the copy process.
    # Its exclusive descriptor is released on completion or process death.
    if [ "$RUNTIME" != "$ROOT" ] && [ -f "$RUNTIME/.worker-stage.lock" ]; then
        ( exec 8<"$RUNTIME/.worker-stage.lock" && flock -s 8 ) || exit 1
    fi
    if [ -r "$RUNTIME/bin/wifi-upload-firewall.sh" ]; then
        sh "$RUNTIME/bin/wifi-upload-firewall.sh" close || true
    fi
    rm -rf "$KL_RUNTIME_TMP"
    if [ "${KL_RUNTIME_CACHED:-0}" != 1 ] && [ "$RUNTIME" != "$ROOT" ]; then
        rm -rf "$RUNTIME" "${RUNTIME}.stage" "$KL_STAGED_BINARIES" "$KL_RUNTIME_OVERFLOW"
        rm -f "$KL_STAGED_PAGE_DECODER"
    elif [ "${KL_RUNTIME_CACHED:-0}" = 1 ]; then
        rm -rf "$KL_RUNTIME_OVERFLOW"
        rm -f "$KL_STAGED_PAGE_DECODER"
    fi
'
trap 'sh -c "$runtime_cleanup"' EXIT
KL_WORKER_STAGE_LOCK=''
export KL_WORKER_STAGE_LOCK

for executable in $executables; do
    [ -x "$bin/$executable" ] || fail "missing $target/$executable"
done
for file in $scripts; do
    [ -r "$RUNTIME/bin/$file" ] || fail "missing $file"
done

export KL_CORE_FRAMEWORK_TOOL="$bin/framework-session"
export KL_CORE_FB_TOOL="$bin/fb-session"
export KL_CORE_SCREEN_REFRESH="$bin/screen-refresh"
export KL_CORE_PORTABLE_TOOL="$RUNTIME/bin/portable-session.sh"
export KL_CORE_POWER_PUBLISHER="$RUNTIME/bin/power-ready.lua"
export KL_CORE_POWER_TOOL="$RUNTIME/bin/power-session.sh"
export KL_CORE_PORTABLE_POWER_TOOL="$RUNTIME/bin/portable-power-session.sh"
export KL_CORE_POWER_ROUTE_ROOT="$PRIVATE/power-routes"
export KL_CORE_USB_STATE_TOOL="$RUNTIME/bin/usb-state.sh"
export KL_KOREADER_CHECK="$RUNTIME/start.sh"
load_launch_profile() {
    cache="${KL_LAUNCH_PROFILE_CACHE:-/var/run/kindle-legado-launch-profile}"
    sig=''
    if [ "$RUNTIME" != "$ROOT" ] && [ -z "${KL_CORE_RELEASE_TEST_FS:-}" ] &&
       [ -r /proc/sys/kernel/random/boot_id ] && [ -r "$ROOT/bin/$target/device-info" ]; then
        boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || :)
        dev_sig=$(stat -Lc %s:%Y "$ROOT/bin/$target/device-info" 2>/dev/null || :)
        if [ -n "$boot_id" ] && [ -n "$dev_sig" ]; then
            sig="v2|$boot_id|$target|$dev_sig"
        fi
    fi
    if [ -n "$sig" ] && [ -f "$cache" ] && [ ! -L "$cache" ] &&
       [ "$(stat -c %u "$cache" 2>/dev/null || echo 1)" = 0 ]; then
        cached=$(cat "$cache" 2>/dev/null || :)
        case "$cached" in
            "$sig|"*)
                cand=${cached#"$sig|"}
                set -f
                set -- $cand
                set +f
                if [ "$#" -eq 5 ] && [ "$cand" = "$1 $2 $3 $4 $5" ]; then
                    case "$1" in
                        ''|unknown|Unknown|KindleXMigu|*[!A-Za-z0-9]*) ;;
                        *) case "$2" in
                            classic|zelda|rex|mtk|pearl|sunxi)
                                case "$3:$4:$5" in
                                    [01]:[01]:[01]) profile=$cand; return 0 ;;
                                esac ;;
                        esac ;;
                    esac
                fi
                ;;
        esac
    fi
    profile=$("$bin/device-info" --launch-profile) || return 1
    if [ -n "$sig" ]; then
        tmp_cache="${cache}.tmp.$$"
        if (umask 077; printf '%s|%s\n' "$sig" "$profile" > "$tmp_cache" 2>/dev/null) &&
           chmod 600 "$tmp_cache" 2>/dev/null && mv -f "$tmp_cache" "$cache" 2>/dev/null; then
            :
        else
            rm -f "$tmp_cache" 2>/dev/null || :
        fi
    fi
    return 0
}

PROFILE_VERIFIED=0
if load_launch_profile; then
    IFS=' ' read -r KL_CORE_DEVICE_MODEL KL_CORE_EINK_DRIVER KL_CORE_REVERSE_PAGE_KEYS fsr KL_CORE_HAS_FRONTLIGHT <<EOF
$profile
EOF
    PROFILE_VERIFIED=1
elif [ "$recovering" = 1 ]; then
    # A pending journal may still use the previous installation's staged binary.
    KL_CORE_DEVICE_MODEL=$("$bin/device-info" --model) || fail 'unknown Kindle'
    KL_CORE_EINK_DRIVER=$("$bin/device-info" --driver) || fail 'unknown display'
    KL_CORE_REVERSE_PAGE_KEYS=$("$bin/device-info" --reverse) || fail 'unknown page keys'
    KL_CORE_HAS_FRONTLIGHT=$("$bin/device-info" --frontlight)
    fsr=$("$bin/device-info" --fsr)
else
    fail 'cannot read Kindle hardware profile'
fi
export KL_CORE_DEVICE_MODEL KL_CORE_EINK_DRIVER KL_CORE_REVERSE_PAGE_KEYS KL_CORE_HAS_FRONTLIGHT
export KL_COVER_STATE=''
if [ "$KL_CORE_DEVICE_MODEL" = Voyage ]; then
    cover=/sys/devices/system/wario_hall/wario_hall0/hall_detect
    if [ -r "$cover" ]; then KL_COVER_STATE="$cover"; fi
fi
export KL_CORE_FSR_TOOL=''
if [ "$fsr" = 1 ]; then export KL_CORE_FSR_TOOL="$bin/fsr-session"; fi
export KL_CORE_PORTABLE_LUA=''
if [ -x /usr/bin/lua ]; then export KL_CORE_PORTABLE_LUA=/usr/bin/lua; fi
export KL_CORE_FRAMEWORK_MODE=portable KL_CORE_PORTABLE_WARM=1 KL_CORE_RESET_PILLOW=0
export KL_CORE_NATIVE_SLEEP=0 KL_CORE_POWER_ROUTE=0 KL_CORE_USB_GUARD=1
unset KL_CORE_LAUNCH_TOKEN

if [ "${1:-}" = --recover ]; then
    sh "$RUNTIME/bin/kindle-session.sh" --recover
    exit
fi
if [ "$recovering" = 1 ]; then
    sh "$RUNTIME/bin/kindle-session.sh" --recover || fail 'previous session has not recovered'
    if [ -d "$update" ] && [ ! -f "$GUARD/pending" ] && [ ! -d "$PRIVATE/runs/active" ]; then
        export KL_DOCUMENT_LAUNCH=resume
        exec /bin/sh "$ROOT/start.sh" "$@"
    fi
    stage_runtime || fail 'cannot prepare the current native runtime'
fi
KL_LIGHT_MODE=0
if light_mode_ready; then KL_LIGHT_MODE=1; fi
export KL_LIGHT_MODE
if [ "$KL_LIGHT_MODE" = 1 ]; then
    if [ "${KL_RUNTIME_CACHED:-0}" != 1 ]; then
        start_worker_staging "${1:-}"
    fi
    read -r _kl_up_pf0 _ </proc/uptime 2>/dev/null || _kl_up_pf0=?
    light_preflight || fail 'launch preflight failed'
    KL_CORE_FRAMEWORK_MODE=light
    KL_CORE_NATIVE_SLEEP=1
    KL_CORE_POWER_ROUTE=0
    KL_COVER_STATE=''
    if [ -d /dev/shm ] && [ ! -L /dev/shm ] && [ -z "${KL_CORE_RELEASE_TEST_FS:-}" ]; then
        export KL_CORE_LIGHT_SNAPSHOT_ROOT=/dev/shm/kindle-legado-stock-frames
    fi
else
    [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || :
    if [ "${KL_RUNTIME_CACHED:-0}" = 1 ]; then
        KL_RUNTIME_CACHED=0
        RUNTIME=/var/run/kindle-legado-runtime
        bin="$RUNTIME/bin/$target"
        stage_runtime || fail 'cannot prepare native runtime'
        export KL_CORE_FRAMEWORK_TOOL="$bin/framework-session"
        if [ "$fsr" = 1 ]; then export KL_CORE_FSR_TOOL="$bin/fsr-session"; fi
        export KL_CORE_FB_TOOL="$bin/fb-session"
        export KL_CORE_SCREEN_REFRESH="$bin/screen-refresh"
        export KL_CORE_PORTABLE_TOOL="$RUNTIME/bin/portable-session.sh"
        export KL_CORE_POWER_PUBLISHER="$RUNTIME/bin/power-ready.lua"
        export KL_CORE_POWER_TOOL="$RUNTIME/bin/power-session.sh"
        export KL_CORE_PORTABLE_POWER_TOOL="$RUNTIME/bin/portable-power-session.sh"
        export KL_CORE_USB_STATE_TOOL="$RUNTIME/bin/usb-state.sh"
        export KL_KOREADER_CHECK="$RUNTIME/start.sh"
    fi
    if [ "${KL_LIGHT_FAST_DETACH:-0}" = 1 ]; then
        wait_document_launcher >> "$PRIVATE/launch.log" 2>&1 || fail 'document launcher is still active'
    fi
    KL_PREFLIGHT_PROFILE_VERIFIED="$PROFILE_VERIFIED" sh "$RUNTIME/preflight.sh" >> "$PRIVATE/launch.log" 2>&1 || fail 'launch preflight failed'
    start_worker_staging "${1:-}"
    if [ -e /var/local/system/userpasswdenabled ] || [ -L /var/local/system/userpasswdenabled ]; then
        : # Stock handles authentication after taking the display back.
    elif [ "$KL_CORE_DEVICE_MODEL" = Voyage ]; then
        if voyage_power_supported; then
            KL_CORE_FRAMEWORK_MODE=pause
            KL_CORE_NATIVE_SLEEP=1 KL_CORE_POWER_ROUTE=1
        fi
    elif sh "$KL_CORE_PORTABLE_POWER_TOOL" --check >> "$PRIVATE/launch.log" 2>&1; then
        KL_CORE_NATIVE_SLEEP=1 KL_CORE_POWER_ROUTE=1
    fi
    # Whitney reports its power button outside evdev, so the reader needs powerd.
    if [ "$KL_CORE_DEVICE_MODEL" = Touch2011 ] && [ "$KL_CORE_NATIVE_SLEEP" != 1 ]; then
        fail 'Kindle Touch requires a verified native power route'
    fi
    if [ "$KL_CORE_NATIVE_SLEEP" = 1 ]; then KL_COVER_STATE=''; fi
fi
unset KL_LIGHT_FAST_DETACH
# On Voyage both the strict pause path and the light path set native sleep
# only after checking the firmware and framework. Hide the switch otherwise.
if light_profile_supported && { [ "$KL_CORE_DEVICE_MODEL" != Voyage ] || [ "$KL_CORE_NATIVE_SLEEP" = 1 ]; }; then
    export KL_FAST_START_FILE="$PRIVATE/experimental-fast-start"
fi
if [ ! -d "$ROOT/data" ] || [ -L "$ROOT/data" ] || [ -f "$ROOT/data/.legacy-imported" ] || [ -f "$ROOT/backups/.restore-pending" ]; then
    prepare_data >> "$PRIVATE/launch.log" 2>&1 || fail 'cannot prepare USB reading data'
fi
if [ "$recovering" != 0 ] || [ ! -f "$PRIVATE/clean-exit" ] || [ -L "$PRIVATE/clean-exit" ]; then
    discard_interrupted_writes >> "$PRIVATE/launch.log" 2>&1 || printf '%s\n' 'Kindle-Legado: interrupted writes could not be discarded' >&2
fi

export KL_READER="$bin/kindle-legado"
export KL_FONT=/mnt/us/fonts/LXGWWenKai-Regular.ttf
export KL_MENU_FONT=/mnt/us/fonts/AlibabaPuHuiTi-3-55-Regular.ttf
export KL_EMOJI_FONT=/mnt/us/fonts/noto/NotoEmoji.ttf
export KL_STARTUP_ICON="$ROOT/assets/launch-icon.png"
export KL_READER_STYLE="$ROOT/data/reader-style.conf"
export KL_READER_SCRIPT="$ROOT/data/simplified"
export KL_DICTIONARY="$ROOT/assets/cedict.tsv"
export KL_PARAGRAPH_COMMENTS="$ROOT/data/paragraph-comments"
export KL_CHAPTER="$ROOT/inbox/chapter.txt"
export KL_POSITION="$ROOT/data/position.json"
export KL_BOOK="$ROOT/inbox/book.json"
export KL_WORKER="$bin/kindle-worker"
if [ "$RUNTIME" != "$ROOT" ]; then
    export KL_SOURCE_AUTH="$PRIVATE/source-auth"
    export KL_SOURCE_CACHE="$PRIVATE/script-cache"
    export KL_COVER_THUMB_CACHE="$PRIVATE/cover-thumbs"
    if [ "${KL_RUNTIME_CACHED:-0}" = 1 ]; then
        mkdir -p "$KL_RUNTIME_TMP" && chmod 700 "$KL_RUNTIME_TMP" || fail 'cannot prepare runtime temp dir'
        export KL_SOURCE_SESSION="$KL_RUNTIME_TMP/source-cookies"
        export KL_SOURCE_MEMORY="$KL_RUNTIME_TMP/script-cache"
    else
        export KL_SOURCE_SESSION="$RUNTIME/source-cookies"
        export KL_SOURCE_MEMORY="$RUNTIME/script-cache"
    fi
else
    unset KL_SOURCE_AUTH KL_SOURCE_SESSION KL_SOURCE_CACHE KL_SOURCE_MEMORY KL_COVER_THUMB_CACHE
fi
export KL_UPLOAD_FIREWALL="$RUNTIME/bin/wifi-upload-firewall.sh"
export KL_WORKER_STATE="$ROOT/data/source-state"
export KL_LOCAL_BOOKS="$ROOT/data/books"
export KL_INBOX="$ROOT/inbox"
export KL_PROGRESS="$ROOT/data/progress"
# The statically linked reader needs the same local offset as the stock clock.
offset=$(date +%z 2>/dev/null) || offset=
case "$offset" in
    +[0-9][0-9][0-9][0-9]) sign=- ;;
    -[0-9][0-9][0-9][0-9]) sign=+ ;;
    *) offset= ;;
esac
if [ -n "$offset" ]; then
    hours=${offset%??}; hours=${hours#?}; minutes=${offset#???}
    export TZ="UTC$sign$hours:$minutes"
fi
worker_available() {
    if [ -n "${KL_WORKER_STAGE_LOCK:-}" ] && [ -f "$KL_WORKER_STAGE_LOCK" ]; then
        [ -r "$ROOT/bin/$target/kindle-worker" ]
    else
        [ -x "$KL_WORKER" ]
    fi
}
[ -f "$KL_FONT" ] && [ -s "$KL_FONT" ] && [ -r "$KL_FONT" ] ||
    fail 'missing reading font in /mnt/us/fonts'
if [ -e "$KL_BOOK" ]; then
    [ -s "$KL_BOOK" ] && [ -r "$KL_BOOK" ] && worker_available || fail 'book or source engine unavailable'
    KL_POSITION="$ROOT/data/book-position.json"
elif [ -e "$KL_CHAPTER" ]; then
    [ -s "$KL_CHAPTER" ] && [ -r "$KL_CHAPTER" ] || fail 'invalid inbox/chapter.txt'
else
    worker_available || fail 'source engine unavailable'
    if [ ! -d "$KL_PROGRESS" ] || [ ! -d "$KL_INBOX/books" ]; then
        mkdir -p "$KL_PROGRESS" "$KL_INBOX/books" || fail 'reading data directory unavailable'
    fi
    [ -d "$KL_INBOX/wallpapers" ] || mkdir -p "$KL_INBOX/wallpapers" 2>/dev/null || :
    [ -d "$KL_INBOX/dictionaries" ] || mkdir -p "$KL_INBOX/dictionaries" 2>/dev/null || :
    [ -d "$KL_INBOX/covers" ] || mkdir -p "$KL_INBOX/covers" 2>/dev/null || :
fi
[ -x "$RUNTIME/bin/open-reader.sh" ] || fail 'missing reader entry'
koreader_active && fail 'another reading application is active'
# Clear the clean-exit marker before handing off; only a clean recovery restores it.
rm -f "$PRIVATE/clean-exit"
# The watchdog can outlive the runner and must release the staged runtime itself.
export KL_RUNTIME_CLEANUP="$runtime_cleanup"
trap - EXIT
# The recovery journal identifies the runner by its own session and process group.
setsid sh -c '
    trap "" HUP
    setsid sh "$RUNTIME/bin/kindle-session.sh" "$RUNTIME/bin/open-reader.sh" "$1"
    result=$?
    [ -n "${KL_LIGHT_ISOLATE_READY:-}" ] && [ -d "${KL_LIGHT_ISOLATE_READY%/*}" ] && touch "$KL_LIGHT_ISOLATE_READY" 2>/dev/null || :
    sh -c "$2"
    if [ "$result" = 0 ] && [ ! -f "$KL_CORE_GUARD_DIR/pending" ] && [ ! -d "$KL_CORE_RUN_ROOT/active" ]; then
        touch "$KL_CORE_PRIVATE_DIR/clean-exit" 2>/dev/null || :
    fi
    exit "$result"
' sh "$limit" "$runtime_cleanup" \
    >> "$PRIVATE/launch.log" 2>&1 </dev/null &
