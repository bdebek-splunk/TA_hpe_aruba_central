#!/usr/bin/env bash
# End-to-end test: Splunk (default 10.6.1) + mock Aruba Central API.
#   tests/e2e/run_e2e.sh [path/to/TA.tar.gz]      (build first: scripts/build.sh)
# Starts from a fresh stack and leaves it running for inspection; stop with:
#   SPLUNK_PASSWORD=unused docker compose -f tests/e2e/docker-compose.yml down -v
# (compose refuses every command, down included, while SPLUNK_PASSWORD is unset)
set -euo pipefail
if [ -n "${1:-}" ]; then
  TA_PKG="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
fi
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
TA_PKG="${TA_PKG:-$(ls -t "$ROOT"/dist/TA_hpe_aruba_central-*.tar.gz | head -1)}"
C=aruba-e2e-splunk
MGMT=https://localhost:18089

[ -f certs/ca.pem ] || ./make_certs.sh
[ -f certs/.splunk_pw ] || echo "E2e-$(openssl rand -hex 8)" > certs/.splunk_pw
SPLUNK_PASSWORD="$(cat certs/.splunk_pw)"
export SPLUNK_PASSWORD
AUTH=(-u "admin:$SPLUNK_PASSWORD")

wait_mgmt() {
  for _ in $(seq 1 90); do
    if curl -sk -o /dev/null -w "%{http_code}" "${AUTH[@]}" "$MGMT/services/server/info" 2>/dev/null | grep -q 200; then
      return 0
    fi
    sleep 5
  done
  echo "splunkd did not come up" >&2
  exit 1
}

rest() { curl -sk "${AUTH[@]}" -o /dev/null -w "%{http_code}" "$@"; }

search() {
  curl -sk "${AUTH[@]}" "$MGMT/services/search/jobs/export" -d output_mode=csv -d earliest_time=-4h \
    --data-urlencode "search=$1" | tail -n +2
}

# A stack left from an earlier run keeps Splunk's etc/var volumes, set up with that run's admin
# password; the new container's provisioning then fails to log in. Always start fresh.
docker compose down -v --remove-orphans >/dev/null 2>&1 || true
docker compose up -d
wait_mgmt

# Trust the mock CA for the TA's requests (same mechanism as for a TLS-inspecting proxy).
docker exec -u splunk "$C" bash -c 'f=/opt/splunk/etc/splunk-launch.conf
grep -q "^REQUESTS_CA_BUNDLE=" $f || { [ -n "$(tail -c1 $f)" ] && echo >> $f; echo "REQUESTS_CA_BUNDLE=/certs/ca.pem" >> $f; }'

docker cp "$TA_PKG" "$C:/tmp/ta.tgz"
docker exec -u root "$C" chown splunk /tmp/ta.tgz
docker exec -u splunk "$C" /opt/splunk/bin/splunk install app /tmp/ta.tgz -update 1 -auth "admin:$SPLUNK_PASSWORD" 2>&1 \
  | grep -v "^WARNING"
docker restart "$C" >/dev/null
sleep 20
wait_mgmt

B="$MGMT/servicesNS/nobody/TA_hpe_aruba_central"
ACCOUNT=(-d base_url=https://mock-aruba:8443 -d token_url=https://mock-aruba:8443/as/token.oauth2
         -d client_id=e2e-client -d max_rps=5)
body=$(curl -sk "${AUTH[@]}" "$B/TA_hpe_aruba_central_account?output_mode=json" -d name=e2e_bad "${ACCOUNT[@]}" \
  -d client_secret=wrong)
echo "$body" | grep -q "Token request rejected" || { echo "FAIL: wrong secret not rejected: $body" >&2; exit 1; }
echo "$body" | grep -q "wrong" && { echo "FAIL: secret echoed in error message" >&2; exit 1; }
code=$(rest "$B/TA_hpe_aruba_central_account/e2e")
if [ "$code" != 200 ]; then
  code=$(rest "$B/TA_hpe_aruba_central_account" -d name=e2e "${ACCOUNT[@]}" -d client_secret=e2e-secret)
  [ "$code" = 201 ] || { echo "FAIL: account creation ($code)" >&2; exit 1; }
fi

# A role with list_storage_passwords but without admin must not see this add-on's secrets.
rest "$MGMT/services/authorization/roles" -d name=e2e_secret_reader -d imported_roles=user \
  -d capabilities=list_storage_passwords >/dev/null
rest "$MGMT/services/authentication/users" -d name=e2e_reader -d password="$SPLUNK_PASSWORD" \
  -d roles=e2e_secret_reader >/dev/null
seen=$(curl -sk -u "e2e_reader:$SPLUNK_PASSWORD" "$MGMT/servicesNS/-/-/storage/passwords?output_mode=json&count=0" \
  | grep -c "TA_hpe_aruba_central" || true)
[ "$seen" = 0 ] || { echo "FAIL: non-admin role with list_storage_passwords can read the add-on's secrets" >&2; exit 1; }
echo "secrets hidden from non-admins: yes"

# A user without admin_all_objects must be stopped by splunkd before the add-on's handlers run
# (the account handler would otherwise send requests to any URL before the write is refused).
rest "$MGMT/services/authentication/users" -d name=e2e_user -d password="$SPLUNK_PASSWORD" -d roles=user >/dev/null
LOWPRIV=(-u "e2e_user:$SPLUNK_PASSWORD")
code=$(curl -sk "${LOWPRIV[@]}" -o /dev/null -w "%{http_code}" "$B/TA_hpe_aruba_central_account" \
  -d name=e2e_lowpriv "${ACCOUNT[@]}" -d client_secret=e2e-secret)
[ "$code" = 403 ] || { echo "FAIL: non-admin account create returned $code, expected 403" >&2; exit 1; }
code=$(curl -sk "${LOWPRIV[@]}" -o /dev/null -w "%{http_code}" "$B/TA_hpe_aruba_central_aruba_central_wireless" \
  -d name=e2e_lowpriv -d account=e2e -d index=main -d interval=60)
[ "$code" = 403 ] || { echo "FAIL: non-admin input create returned $code, expected 403" >&2; exit 1; }
echo "non-admin writes refused:       yes"

create_input() {  # type interval [extra -d args]; fails the test on any unexpected status
  local type=$1 interval=$2 url code
  shift 2
  url="$B/TA_hpe_aruba_central_$type"
  if [ "$(rest "$url/e2e_${type#aruba_central_}")" != 200 ]; then
    code=$(curl -sk "${AUTH[@]}" -o /tmp/e2e_body -w "%{http_code}" "$url" -d name="e2e_${type#aruba_central_}" \
      -d account=e2e -d index=main -d interval="$interval" "$@")
    [ "$code" = 201 ] || { echo "FAIL: creating $type input returned $code: $(head -c 500 /tmp/e2e_body)" >&2; exit 1; }
  fi
  code=$(curl -sk "${AUTH[@]}" -o /tmp/e2e_body -w "%{http_code}" "$url/e2e_${type#aruba_central_}" -d disabled=0)
  [ "$code" = 200 ] || { echo "FAIL: enabling $type input returned $code: $(head -c 500 /tmp/e2e_body)" >&2; exit 1; }
}
# Invalid input fields are refused by the REST handlers, not only by the UI. splunkd answers any
# error raised by a UCC handler with HTTP 500 (even "not found"), so check the message, and check
# with splunkd's own data/inputs endpoint (a real 404) that nothing was saved.
refused() {  # input_type name expected_message [-d args]
  local type=$1 name=$2 msg=$3 body
  shift 3
  body=$(curl -sk "${AUTH[@]}" "$B/TA_hpe_aruba_central_$type?output_mode=json" -d name="$name" "$@")
  echo "$body" | grep -qF "$msg" || { echo "FAIL: $name not refused with '$msg': $body" >&2; exit 1; }
  [ "$(rest "$B/data/inputs/$type/$name")" = 404 ] || { echo "FAIL: $name was saved although refused" >&2; exit 1; }
}
refused aruba_central_ap_throughput e2e_bad_iface 'Not matching the pattern: ^(WIRELESS|WIRED|LTE)$' \
  -d account=e2e -d index=main -d interval=300 -d interface_type=ETHERNET
refused aruba_central_wireless e2e_bad_account "Account 'missing' does not exist" \
  -d account=missing -d index=main -d interval=60
echo "invalid input fields refused:   yes"

create_input aruba_central_wireless 60
create_input aruba_central_ap_throughput 300 -d interface_type=WIRELESS
create_input aruba_central_inventory 300
create_input aruba_central_health 60

echo "waiting for the first collection runs..."
sleep 90

fail=0
for st in ap swarm ap_throughput device device_inventory site_health alert; do
  n=$(search "search index=main sourcetype=aruba:central:$st | stats count" | tr -d '"')
  printf "%-32s %s\n" "aruba:central:$st" "${n:-0}"
  [ "${n:-0}" -gt 0 ] || fail=1
done
sites=$(search 'search index=main sourcetype=aruba:central:site_health | stats dc(siteName)' | tr -d '"')
echo "distinct sites (expect 3):      ${sites:-0}"
[ "${sites:-0}" = 3 ] || fail=1
dups=$(search 'search index=main sourcetype=aruba:central:ap_throughput | stats count by serialNumber _time | where count>1 | stats count' | tr -d '"')
echo "duplicate throughput samples:   ${dups:-0}"
[ "${dups:-0}" = 0 ] || fail=1
errs=$(search 'search index=_internal source=*ta_hpe_aruba_central_*_e2e_* log_level=ERROR | stats count' | tr -d '"')
echo "TA errors in _internal:         ${errs:-0}"
[ "${errs:-0}" = 0 ] || fail=1

[ "$fail" = 0 ] && echo "E2E PASSED" || { echo "E2E FAILED" >&2; exit 1; }
