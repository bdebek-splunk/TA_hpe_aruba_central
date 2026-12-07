#!/usr/bin/env bash
# Assertions sourced by run_e2e.sh. Use its existing REST and SPL helpers.

ensure_acl_fixture() {
  local collection=$1 name=$2 code
  shift 2
  code=$(rest "$MGMT/services/$collection/$name") || return 1
  if [ "$code" = 200 ]; then
    return 0
  fi
  if [ "$code" = 404 ]; then
    code=$(rest "$MGMT/services/$collection" -d "name=$name" "$@") || return 1
    case "$code" in 200|201) return 0 ;; esac
  fi
  echo "FAIL: preparing ACL fixture $name returned HTTP $code" >&2
  return 1
}

read_splunk_json() {
  local response code
  response=$(curl -skS --max-time 20 -w '\n%{http_code}' "$@") || return 1
  code=${response##*$'\n'}
  [ "$code" = 200 ] || { echo "FAIL: Splunk ACL check returned HTTP $code" >&2; return 1; }
  printf '%s\n' "${response%$'\n'*}"
}

verify_secret_acl() {
  local endpoint="$MGMT/servicesNS/-/-/storage/passwords?output_mode=json&count=0"
  local -a reader=(-u "e2e_reader:$SPLUNK_PASSWORD")
  ensure_acl_fixture authorization/roles e2e_secret_reader -d imported_roles=user \
    -d capabilities=list_storage_passwords || return 1
  ensure_acl_fixture authentication/users e2e_reader -d "password=$SPLUNK_PASSWORD" \
    -d roles=e2e_secret_reader || return 1

  read_splunk_json "${reader[@]}" "$MGMT/services/authentication/current-context?output_mode=json" \
    | python3 -c '
import json, sys

context = json.load(sys.stdin)["entry"][0]["content"]
capabilities = context["capabilities"]
if (context["username"] != "e2e_reader" or "e2e_secret_reader" not in context["roles"]
        or "list_storage_passwords" not in capabilities or "admin_all_objects" in capabilities):
    sys.exit("FAIL: the ACL test reader lacks the expected identity or capabilities")
' || return 1

  read_splunk_json "${AUTH[@]}" "$endpoint" | python3 -c '
import json, sys

realm = "__REST_CREDENTIAL__#TA_hpe_aruba_central#configs/conf-ta_hpe_aruba_central_account"
entries = json.load(sys.stdin)["entry"]
if not any(entry["content"]["realm"] == realm
           and entry["content"]["username"].split("``splunk_cred_sep``", 1)[0] == "e2e"
           and entry["content"].get("clear_password") for entry in entries):
    sys.exit("FAIL: admin could not see the test account credential")
' || return 1

  read_splunk_json "${reader[@]}" "$endpoint" | python3 -c '
import json, sys

entries = json.load(sys.stdin)["entry"]
if not isinstance(entries, list):
    sys.exit("FAIL: invalid storage/passwords response")
if any(entry["acl"]["app"].lower() == "ta_hpe_aruba_central" for entry in entries):
    sys.exit("FAIL: non-admin role with list_storage_passwords can see the add-on credential")
'
}

wait_for_throughput_polls() {
  # Allow for earlier local fixtures that still have the old 300s interval.
  local since=$1 deadline=$((SECONDS + 660)) progress polls emitted indexed
  while (( SECONDS < deadline )); do
    progress=$(search "search index=_internal source=*ta_hpe_aruba_central_ap_throughput_e2e_ap_throughput.log earliest=$since action=throughput_collected | stats count as polls sum(samples) as emitted" | tr -d '"') || return 1
    IFS=, read -r polls emitted <<< "$progress"
    if [[ "$polls" =~ ^[0-9]+$ && "$emitted" =~ ^[0-9]+$ ]] && (( polls >= 2 )); then
      # A completion message can be searchable before the corresponding throughput events.
      indexed=$(search "search index=main sourcetype=aruba:central:ap_throughput | where _indextime >= $since | stats count" | tr -d '"') || return 1
      if [[ "$indexed" =~ ^[0-9]+$ ]] && (( indexed >= emitted )); then
        printf 'throughput polls completed:     %s\n' "$polls"
        return 0
      fi
    fi
    sleep 10
  done
  echo 'FAIL: timed out waiting for two completed throughput polls and their indexed samples' >&2
  return 1
}
