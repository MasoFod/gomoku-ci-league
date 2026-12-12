#!/usr/bin/env bash
# Deploy this directory to the host that runs the league.
#
# The server keeps a plain copy of operator/ (no git, no CI runner), so this
# script is the only thing that puts code there.  It needs nothing but ssh and
# tar on both ends: the files travel as a tar stream and md5 sums decide what
# actually changed.
#
#   ./deploy.sh                     # deploy to san-jose:~/gomoku
#   ./deploy.sh --dry-run           # list the differences, change nothing
#   ./deploy.sh --host vps --dir srv/gomoku
#   ./deploy.sh --no-restart        # sync files only
#
# Everything that belongs to the deployment rather than to the code is left
# alone: .env, docker-compose.yml.bak, and the named volume holding arena.db.
set -euo pipefail

HOST="${ARENA_DEPLOY_HOST:-san-jose}"
DIR="${ARENA_DEPLOY_DIR:-gomoku}"
DRY_RUN=0
RESTART=1

usage() {
  sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^#\{1,\} \{0,1\}//'
}

while (($#)); do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --host) HOST="${2:?--host needs a value}"; shift ;;
    --dir) DIR="${2:?--dir needs a value}"; shift ;;
    --no-restart) RESTART=0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$DIR" in
  /*|~/*) ROOT="$DIR" ;;
  *) ROOT="~/$DIR" ;;
esac

# The same exclusions on both sides, so the two listings can be compared.
# find and tar spell them differently; the two lists must stay in step.
FIND_EXCLUDES=(
  -not -path './.env'
  -not -path './.venv/*'
  -not -path './.pytest_cache/*'
  -not -path '*/__pycache__/*'
  -not -name '*.bak'
)
TAR_EXCLUDES=(
  --exclude='./.env'
  --exclude='./.venv'
  --exclude='./.pytest_cache'
  --exclude='*/__pycache__'
  --exclude='*.bak'
)

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST")
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say() { printf '\n== %s ==\n' "$1"; }

say "预检 $HOST:$ROOT"
# The remote directory is resolved once, to an absolute path.  ``~`` is only
# expanded by the shell that types it, so every later use -- ``tar -C``, the
# backup path, ``docker compose cp`` -- has to see the real path instead.
ROOT_ABS=$("${SSH[@]}" bash -s -- "$ROOT" <<'REMOTE' | tail -n 1
set -euo pipefail
cd "$1" || { echo "目录 $1 不存在" >&2; exit 1; }
test -f docker-compose.yml || { echo "没有 docker-compose.yml，$1 不像部署目录" >&2; exit 1; }
test -f .env || { echo "没有 .env，先按 .env.example 建一份" >&2; exit 1; }
command -v docker >/dev/null || { echo "服务器上没有 docker" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "服务器上没有 docker compose v2" >&2; exit 1; }
command -v tar >/dev/null || { echo "服务器上没有 tar" >&2; exit 1; }
pwd
REMOTE
)
echo "  $HOST:$ROOT_ABS"

remote() { "${SSH[@]}" bash -s -- "$ROOT_ABS" "$@"; }

say "比较 md5"
( cd "$HERE" && find . -type f "${FIND_EXCLUDES[@]}" -exec md5sum {} + | sort -k2 ) >"$WORK/local.md5"
remote <<'REMOTE' >"$WORK/remote.md5"
set -euo pipefail
cd "$1"
find . -type f \
  -not -path './.env' -not -path './.venv/*' -not -path './.pytest_cache/*' \
  -not -path '*/__pycache__/*' -not -name '*.bak' \
  -exec md5sum {} + | sort -k2
REMOTE

changed=$(
  awk 'NR==FNR { remote[$2] = $1; next }
       { if (!($2 in remote)) print "  + " $2
         else if (remote[$2] != $1) print "  ~ " $2 }' \
      "$WORK/remote.md5" "$WORK/local.md5"
)
stale=$(
  awk 'NR==FNR { local[$2] = 1; next }
       { if (!($2 in local)) print "  - " $2 }' \
      "$WORK/local.md5" "$WORK/remote.md5"
)
if [ -z "$changed" ]; then
  echo "  代码与服务器一致"
else
  printf '  本地更新（+ 新增，~ 内容不同）：\n%s\n' "$changed"
fi
if [ -n "$stale" ]; then
  printf '  仅存在于服务器（不会删除，确认后手工清理）：\n%s\n' "$stale"
fi

if ((DRY_RUN)); then
  say "试运行结束"
  echo "  没有备份、没有复制、没有重启"
  exit 0
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
# Next to the deployment directory rather than in ``~``: --dir must not silently
# move the backup somewhere the operator does not expect.
BACKUP="$(dirname "$ROOT_ABS")/gomoku-backup-$STAMP.tgz"
DB_BACKUP="$(dirname "$ROOT_ABS")/gomoku-backup-$STAMP.db"

say "备份代码到 $BACKUP"
remote "$BACKUP" <<'REMOTE'
set -euo pipefail
cd "$1"
tar czf "$2" server docker-compose.yml .env
ls -lh "$2" | awk '{print "  " $5, $9}'
REMOTE

say "备份数据库到 $DB_BACKUP"
# The match log is the only source of truth and the named volume is the only
# copy of it.  VACUUM INTO runs in a throwaway container that has the volume
# mounted and writes straight into the host directory.
#
# Not ``docker compose exec`` plus ``docker compose cp``: the API's /tmp is a
# tmpfs, which the daemon's copy endpoint cannot see, and an exec inside an ssh
# heredoc swallows the rest of the script from stdin -- both silently, both
# leaving no backup behind.
remote "$DB_BACKUP" <<'REMOTE'
set -euo pipefail
cd "$1"
container=$(docker compose ps -aq api 2>/dev/null || true)
if [ -z "$container" ]; then
  echo "  api 容器不存在，跳过（首次部署没有数据可备份）"
  exit 0
fi
volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$container")
image=$(docker inspect -f '{{.Config.Image}}' "$container")
if [ -z "$volume" ] || [ -z "$image" ]; then
  echo "  找不到数据卷或镜像，跳过数据库备份" >&2
  exit 0
fi
docker run --rm -u 0 -e BACKUP="$2" \
  -v "$volume:/data" -v "$(dirname "$2"):/backup" \
  "$image" python -c "import os,sqlite3; t='/backup/'+os.path.basename(os.environ['BACKUP']); s=sqlite3.connect('/data/arena.db'); s.execute('VACUUM INTO '+repr(t)); s.close(); st=os.stat('/backup'); os.chown(t, st.st_uid, st.st_gid)" \
  </dev/null
ls -lh "$2" | awk '{print "  " $5, $9}'
REMOTE

say "同步文件"
tar czf - -C "$HERE" "${TAR_EXCLUDES[@]}" . \
  | "${SSH[@]}" "tar xzf - -C $(printf '%q' "$ROOT_ABS")"
echo "  已完成（$(printf '%s' "$changed" | grep -c '^  [~+]' || true) 个文件有变化）"

say "确认 .env 里有快照分支"
remote <<'REMOTE'
set -euo pipefail
cd "$1"
if grep -q '^ARENA_SNAPSHOT_BRANCH=' .env; then
  printf '  '
  grep '^ARENA_SNAPSHOT_BRANCH=' .env
else
  printf '\n# Branch the rating snapshot is published to.\nARENA_SNAPSHOT_BRANCH=data\n' >> .env
  echo "  已追加 ARENA_SNAPSHOT_BRANCH=data"
fi
REMOTE

if ((RESTART)); then
  say "重建并重启"
  # The container no longer runs as root, so a named volume created by an image
  # that did still belongs to uid 0 and the new user could not open the database.
  # The existing container is inspected for its volume and image, and a
  # throwaway root container -- with the capabilities compose no longer grants --
  # fixes ownership once.  A fresh deployment has no container and needs none.
  remote <<'REMOTE'
set -euo pipefail
cd "$1"
docker compose build 2>&1 | tail -3
container=$(docker compose ps -aq api 2>/dev/null || true)
if [ -n "$container" ]; then
  volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$container")
  image=$(docker inspect -f '{{.Config.Image}}' "$container")
  if [ -n "$volume" ] && [ -n "$image" ]; then
    docker run --rm -u 0 -v "$volume:/data" "$image" sh -c 'chown -R 10001:10001 /data'
    echo "  /data 归属已修正为 10001"
  fi
fi
docker compose up -d 2>&1 | tail -6
REMOTE
fi

if ((RESTART)); then
  say "自检"
  if ! remote <<'REMOTE'
set -euo pipefail
cd "$1"
code=
for _ in $(seq 1 30); do
  code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' http://127.0.0.1:8000/healthz || true)
  [ "$code" = 200 ] && break
  sleep 1
done
if [ "${code:-}" != 200 ]; then
  echo "healthz 没有起来（最后状态 ${code:-none}）" >&2
  docker compose ps >&2
  docker compose logs --tail 20 api >&2
  exit 1
fi

# The readiness block says which write paths actually work.  A 401 for an
# unsigned report also happens when *no* credential is configured, so it is not
# on its own evidence that results can be accepted.  Spaces are stripped because
# the API serialises compactly and the match below must not depend on that.
ready=$(curl -s -m 5 http://127.0.0.1:8000/healthz | tr -d ' \n')
rankings=$(curl -s -o /dev/null -m 5 -w '%{http_code}' 'http://127.0.0.1:8000/api/rankings?variant=main')
unsigned=$(curl -s -o /dev/null -m 5 -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8000/api/results)
printf '  healthz            %s\n  rankings           %s\n  未签名上报         %s（应为 401）\n  ready              %s\n' "$code" "$rankings" "$unsigned" "$ready"
[ "$rankings" = 200 ] || exit 1
[ "$unsigned" = 401 ] || exit 1
case "$ready" in
  *'"hmac":true'*|*'"oidc":true'*) ;;
  *) echo "没有任何结果上报凭据可用（ARENA_HMAC_KEY / ARENA_REPOSITORY）" >&2; exit 1 ;;
esac
case "$ready" in
  *'"dispatcher":true'*) ;;
  *) echo "派发不可用（ARENA_GITHUB_TOKEN / ARENA_REPOSITORY）" >&2; exit 1 ;;
esac

docker compose ps --format "table {{.Name}}\t{{.Status}}"
echo "  已部署 server/app.py $(md5sum server/app.py | cut -d' ' -f1)"
REMOTE
  then
    say "自检失败，自动回滚"
    remote "$BACKUP" <<'REMOTE'
set -euo pipefail
cd "$1"
tar xzf "$2"
docker compose up -d --build 2>&1 | tail -6
echo "  已回滚到 $2"
REMOTE
    exit 1
  fi
fi

say "完成"
echo "  回滚代码：ssh $HOST 'cd $(printf '%q' "$ROOT_ABS") && tar xzf $(printf '%q' "$BACKUP")'"
echo "  数据库备份：$HOST:$DB_BACKUP"
