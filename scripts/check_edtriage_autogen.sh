#!/usr/bin/env bash
set -euo pipefail

test "${AZURE_WEBAPP_NAME}" = EDTRIAGE
web_args=(--resource-group "${AZURE_RESOURCE_GROUP}" --name "${AZURE_WEBAPP_NAME}")
target="$(az webapp show "${web_args[@]}" --query "{id:id, scm:enabledHostNames[?contains(@, '.scm.')] | [0]}" --output json)"
target_id="$(jq -er '.id' <<< "$target")"
expected_id="/subscriptions/${EXPECTED_SUBSCRIPTION_ID}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.web/sites/edtriage"
test "${target_id,,}" = "$expected_id"
scm_host="$(jq -er '.scm' <<< "$target")"

present="$(az webapp config appsettings list "${web_args[@]}" \
  --query "[?starts_with(name, 'AZURE_OPENAI_') && value != ''].name" --output tsv)"
missing=()
for name in AZURE_OPENAI_ENDPOINT AZURE_OPENAI_API_KEY AZURE_OPENAI_DEPLOYMENT AZURE_OPENAI_API_VERSION; do
  if ! grep -Fxq "$name" <<< "$present"; then missing+=("$name"); fi
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "::error::Missing EDTRIAGE AutoGen app settings: ${missing[*]}"
  exit 1
fi

inspect_provider_scope() {
  local endpoint accounts match
  endpoint="$(az webapp config appsettings list "${web_args[@]}" \
    --query "[?name=='AZURE_OPENAI_ENDPOINT'].value | [0]" --output tsv)"
  if [[ ! "$endpoint" =~ ^https://([A-Za-z0-9-]+)\.(openai\.azure\.com|cognitiveservices\.azure\.com|services\.ai\.azure\.com)(/|$) ]]; then
    echo "The provider endpoint could not be matched to an Azure OpenAI account name."
    return
  fi
  local resource_name="${BASH_REMATCH[1]}"
  if ! accounts="$(az cognitiveservices account list --subscription "${EXPECTED_SUBSCRIPTION_ID}" \
    --query '[].{name:name,local_auth_disabled:properties.disableLocalAuth}' --output json 2>/dev/null)"; then
    echo "The EDTRIAGE deployment identity could not read Azure AI accounts in its subscription."
    return
  fi
  match="$(jq -c --arg name "$resource_name" '[.[] | select((.name | ascii_downcase) == ($name | ascii_downcase))] | .[0]' <<< "$accounts")"
  if [ "$match" = null ]; then
    echo "The configured provider did not match a visible Azure AI account in the Ballynonty subscription."
  else
    echo "A matching Azure AI account is visible in the Ballynonty subscription. Local key authentication disabled: $(jq -r '.local_auth_disabled // false' <<< "$match")."
  fi
}

filename="alter-autogen-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}.json"
# Execute the checked-in diagnostic against the already installed app modules.
# This lets provider checks pick up diagnostic changes independently of a release.
probe_source="$(gzip -nc scripts/verify_decision_explanation.py | base64 -w0)"
command="env PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages python -B -c 'import base64,gzip; exec(gzip.decompress(base64.b64decode(\"${probe_source}\")))' --check-runtime --output /home/LogFiles/${filename}"
for attempt in 1 2 3 4; do
  if output="$(az webapp exec "${web_args[@]}" --mode execute --working-directory /home/site/wwwroot --command "$command" --output none 2>&1)"; then
    break
  fi
  if ! grep -qiE 'web app is busy|web app could not be found or is not running' <<< "$output" || [ "$attempt" -eq 4 ]; then
    printf '%s\n' "$output"
    echo "::error::Azure could not start the AutoGen probe in the app container. Required setting names are present."
    exit 1
  fi
  echo "App Service is warming up. Waiting to retry the AutoGen probe."
  sleep 12
done

token="$(az account get-access-token --query accessToken --output tsv)"
# Remote execution can be acknowledged before the probe starts. Allow time
# for Python startup, the runtime readiness check and all four model calls.
result_deadline=$((SECONDS + 120))
while [ "$SECONDS" -lt "$result_deadline" ]; do
  if result="$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl --config - \
    --fail --silent --max-time 7 "https://${scm_host}/api/vfs/LogFiles/${filename}")"; then
    if jq -e '.runtime_readiness.status == "PASS"' <<< "$result" >/dev/null; then
      echo "Verified the running EDTRIAGE backend, pinned model and cohort using the internal readiness endpoint."
    else
      echo "::error::EDTRIAGE internal readiness check $(jq -cr '.runtime_readiness' <<< "$result")"
      exit 1
    fi
    if jq -e '.status == "PASS"' <<< "$result" >/dev/null; then
      echo "Verified EDTRIAGE AutoGen with a valid four-agent response."
      exit 0
    fi
    if jq -e '.provider_error.http_status == 401' <<< "$result" >/dev/null; then
      inspect_provider_scope
    fi
    echo "::error::EDTRIAGE AutoGen probe $(jq -cr '{status,reason,provider_error}' <<< "$result")"
    exit 1
  fi
  sleep 5
done
echo "::error::EDTRIAGE AutoGen probe produced no readable status."
exit 1
