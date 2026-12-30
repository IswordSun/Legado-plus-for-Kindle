#!/bin/sh
set -eu
exec 9>&-
: "${KL_CORE_SESSION_STATE:?Kindle-Legado reader requires its native recovery session}"
await_worker() {
    if [ -n "${KL_WORKER_STAGE_LOCK:-}" ]; then
        ( exec 8<"$KL_WORKER_STAGE_LOCK" && flock -s 8 ) &&
            [ "$(cat "${KL_WORKER_STAGE_LOCK%.lock}.rc" 2>/dev/null)" = 0 ] || {
            echo 'Kindle-Legado: source engine staging incomplete' >&2
            exit 1
        }
    fi
    [ -x "${KL_WORKER:?}" ] || { echo 'Kindle-Legado: source engine staging failed' >&2; exit 1; }
}
if [ -e "${KL_BOOK:?}" ]; then
    await_worker
    exec "${KL_READER:?}" --book "${KL_FONT:?}" "$KL_BOOK" "${KL_WORKER:?}" \
        "${KL_WORKER_STATE:?}" "${KL_POSITION:?}"
fi
if [ -e "${KL_CHAPTER:?}" ]; then
    exec "${KL_READER:?}" "${KL_FONT:?}" "$KL_CHAPTER" "${KL_POSITION:?}"
fi
await_worker
exec "${KL_READER:?}" --library "${KL_FONT:?}" "${KL_WORKER:?}" "${KL_WORKER_STATE:?}" \
    "${KL_INBOX:?}" "${KL_PROGRESS:?}"
